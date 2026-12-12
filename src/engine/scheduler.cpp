#include "engine/scheduler.hpp"

#include <algorithm>
#include <cmath>
#include <nlohmann/json.hpp>
#include "core/rng.hpp"
#include <charconv>
#include <fstream>
#include <numeric>
#include <stdexcept>
#include <string_view>
#include <tuple>

namespace nosig {
namespace {
std::uint64_t number(std::string_view s) {
  std::uint64_t n = 0;
  const auto [p, ec] = std::from_chars(s.data(), s.data() + s.size(), n);
  if (ec != std::errc{} || p != s.data() + s.size())
    throw std::runtime_error("oracle load: expected unsigned lp,events values");
  return n;
}
std::vector<std::uint64_t> read_load(const std::string& path, std::size_t n) {
  std::ifstream f(path);
  if (!f) throw std::runtime_error("cannot read oracle load: " + path);
  std::vector<std::uint64_t> load(n);
  std::vector<bool> seen(n);
  std::string line;
  bool first = true;
  while (std::getline(f, line)) {
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (first && line == "lp,events") { first = false; continue; }
    first = false;
    const auto comma = line.find(',');
    if (comma == std::string::npos) throw std::runtime_error("oracle load: expected lp,events");
    const auto lp = number(std::string_view(line).substr(0, comma));
    const auto events = number(std::string_view(line).substr(comma + 1));
    if (lp >= n || seen[lp]) throw std::runtime_error("oracle load: duplicate or out-of-range LP");
    seen[lp] = true;
    load[lp] = events;
  }
  if (!f.eof() || std::find(seen.begin(), seen.end(), false) != seen.end())
    throw std::runtime_error("oracle load: every LP must appear exactly once");
  return load;
}
}  // namespace

Scheduler::Scheduler(SchedKind kind, int workers, const ContactPlan& plan,
                     const EngineConfig& config, const std::string& oracle)
    : kind_(kind), period_(config.resort_period), chunk_(std::max(1, config.chunk)),
      order_(plan.num_satellites() + plan.num_stations()), placement_(workers),
      owner_(order_.size()), cursors_(workers), assigned_load_(workers),
      slack_(config.sticky_slack) {
  if (workers < 1) throw std::invalid_argument("scheduler needs at least one worker");
  std::iota(order_.begin(), order_.end(), lp_id_t{0});
  if (period_ == -1) {
    period_ = 0;
    for (std::size_t size = 1; size < order_.size(); size *= 2) ++period_;
  }
  if (kind_ == SchedKind::DynamicClaim) return;
  if (kind_ == SchedKind::StaticGeo || sticky()) {
    const auto sats = plan.num_satellites();
    const auto& stations = plan.stations();
    std::sort(order_.begin() + sats, order_.end(), [&](lp_id_t a, lp_id_t b) {
      const auto& x = stations[a - sats];
      const auto& y = stations[b - sats];
      return std::tie(x.region, x.lon_deg, a) < std::tie(y.region, y.lon_deg, b);
    });
    for (int w = 0; w < workers; ++w) {
      const auto begin = order_.size() * w / workers;
      const auto end = order_.size() * (w + 1) / workers;
      placement_[w].assign(order_.begin() + begin, order_.begin() + end);
      for (auto lp : placement_[w]) owner_[lp] = w;
    }
  } else if ((kind_ == SchedKind::StaticOracle || kind_ == SchedKind::StaticSa)) {
    const auto load = read_load(oracle, order_.size());
    std::sort(order_.begin(), order_.end(), [&](lp_id_t a, lp_id_t b) {
      return load[a] != load[b] ? load[a] > load[b] : a < b;
    });
    std::vector<long double> totals(workers);
    for (auto lp : order_) {
      const auto w = std::min_element(totals.begin(), totals.end()) - totals.begin();
      placement_[w].push_back(lp);
      totals[w] += load[lp];
    }
    if (kind_ == SchedKind::StaticSa) {
      // Sidecar is a complete pilot's immutable memory budgets and station-pair weights.
      nlohmann::json pilot; std::ifstream input(oracle+".sa.json");
      if (!input || !(input >> pilot)) throw std::runtime_error("static-sa needs pilot sidecar: "+oracle+".sa.json");
      const auto memory=pilot.at("lp_memory_counts").get<std::vector<std::uint64_t>>();
      if (memory.size()!=order_.size()) throw std::runtime_error("static-sa pilot LP layout mismatch");
      struct Edge { lp_id_t a,b; double weight; };
      std::vector<Edge> edges;
      double edge_total=0, memory_total=0, event_total=0;
      for (const auto& row:pilot.at("station_pair_counts")) {
        const auto a=row.at(0).get<lp_id_t>(), b=row.at(1).get<lp_id_t>();
        const auto weight=row.at(2).get<std::uint64_t>();
        if (a>=order_.size() || b>=order_.size() || a>=b || !weight) throw std::runtime_error("invalid static-sa pairing edge");
        edges.push_back({a,b,static_cast<double>(weight)}); edge_total+=weight;
      }
      for (auto v:memory) memory_total+=v;
      for (auto v:load) event_total+=v;
      std::vector<int> assignment(order_.size());
      for (int w=0;w<workers;++w) for (auto lp:placement_[w]) assignment[lp]=w;
      const auto score=[&] {
        std::vector<double> event_load(workers),memory_load(workers);
        for (std::size_t lp=0;lp<assignment.size();++lp) {
          event_load[assignment[lp]]+=load[lp]; memory_load[assignment[lp]]+=memory[lp];
        }
        double cost=0;
        for (int w=0;w<workers;++w) {
          if (event_total) cost+=workers*event_load[w]*event_load[w]/(event_total*event_total);
          if (memory_total) cost+=workers*memory_load[w]*memory_load[w]/(memory_total*memory_total);
        }
        for (const auto& e:edges) if (assignment[e.a]!=assignment[e.b]) cost+=e.weight/std::max(1.,edge_total);
        return cost;
      };
      Rng rng(pilot.value("seed",std::uint64_t{1}),rng_stream::kPlacementSA);
      auto best=assignment; double current=score(),best_cost=current;
      constexpr unsigned iterations=20000;
      for (unsigned step=0;step<iterations;++step) {
        const auto lp=rng.below(order_.size());
        const auto target=static_cast<int>(rng.below(workers));
        const auto u=rng.uniform(); // fixed draws per proposal, even for an unchanged map
        const auto old=assignment[lp]; assignment[lp]=target;
        const auto proposed=score();
        const double temperature=.05*std::pow(.001,static_cast<double>(step)/iterations);
        if (proposed<=current || u<std::exp((current-proposed)/temperature)) current=proposed;
        else assignment[lp]=old;
        if (current<best_cost) { best_cost=current; best=assignment; }
      }
      for (auto& bucket:placement_) bucket.clear();
      for (lp_id_t lp=0;lp<best.size();++lp) placement_[best[lp]].push_back(lp);
    }
  } else {
    throw std::invalid_argument("invalid parallel scheduler");
  }
}

std::span<const lp_id_t> Scheduler::claim(int list_owner) {
  auto& cursor = sticky() ? cursors_[list_owner].next : next_;
  const auto& list = sticky() ? placement_[list_owner] : order_;
  const auto begin = cursor.fetch_add(chunk_, std::memory_order_relaxed);
  if (begin >= list.size()) return {};
  return std::span<const lp_id_t>(list).subspan(begin, std::min(chunk_, list.size() - begin));
}

void Scheduler::next_round(std::span<std::uint64_t> load, std::uint64_t rounds) {
  if (!dynamic()) return;
  if (period_ == 0 || rounds % static_cast<unsigned>(period_) == 0) {
    std::sort(order_.begin(), order_.end(), [&](lp_id_t a, lp_id_t b) {
      return load[a] != load[b] ? load[a] > load[b] : a < b;
    });
    if (sticky()) {
      const auto total = std::accumulate(load.begin(), load.end(), 0.L);
      // Sticky LPT: LPs in descending load go to the lightest worker, as in plain LPT, except
      // that an LP stays with its previous owner when that owner is within `margin` of the
      // lightest. Heavy LPs are therefore spread exactly as LPT spreads them (two heavy LPs
      // never share a worker just because they did before), and with unchanged loads the
      // assignment is a fixed point (no LP moves).
      const auto margin = total / placement_.size() * slack_;
      std::fill(assigned_load_.begin(), assigned_load_.end(), 0.L);
      for (auto& list : placement_) list.clear();
      for (auto lp : order_) {
        const int previous = owner_[lp];
        int worker = previous;
        const int lightest =
            std::min_element(assigned_load_.begin(), assigned_load_.end()) - assigned_load_.begin();
        if (load[lp] && assigned_load_[previous] > assigned_load_[lightest] + margin)
          worker = lightest;
        moved_lps_ += worker != previous;
        owner_[lp] = worker;
        assigned_load_[worker] += load[lp];
        placement_[worker].push_back(lp);
      }
      std::fill(load.begin(), load.end(), 0);
    }
    ++resorts_;
  }
  if (sticky()) {
    for (auto& cursor : cursors_) cursor.next.store(0, std::memory_order_relaxed);
  } else {
    next_.store(0, std::memory_order_relaxed);
  }
}
}  // namespace nosig
