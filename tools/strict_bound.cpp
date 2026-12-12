// E1: one bounded-memory union-find per exact lookahead window, including idle windows.
#include <algorithm>
#include <array>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <numeric>
#include <nlohmann/json.hpp>
#include "trace_csv.hpp"
using namespace nosig::analysis;
namespace {
struct Op { unsigned lp; std::array<std::uint64_t,3> states; int count; };
struct DSU {
  std::vector<unsigned> parent;
  explicit DSU(unsigned n) : parent(n) { std::iota(parent.begin(),parent.end(),0); }
  unsigned find(unsigned n) { while (n != parent[n]) { parent[n] = parent[parent[n]]; n = parent[n]; } return n; }
  void join(unsigned a, unsigned b) { a=find(a); b=find(b); if (a>b) std::swap(a,b); parent[b]=a; }
};
}
int main(int argc, char** argv) {
  if (argc < 5 || argc > 6) {
    std::cerr << "usage: strict_bound TRACE_DIR OUTPUT.csv C144|C528|C1584 direct|memory [REP]\n"; return 2;
  }
  try {
    const std::filesystem::path dir(argv[1]);
    nlohmann::json meta; std::ifstream input(dir/"trace.json"); input >> meta;
    const auto length = meta.at("lookahead_ns").get<std::int64_t>();
    const auto end = meta.at("ops_end_ns").get<std::int64_t>();
    const auto n = meta.at("num_lps").get<unsigned>();
    if (length <= 0 || end <= 0 || !n) throw std::runtime_error("invalid trace metadata");
    const auto rep = argc == 6 ? std::stoul(argv[5]) : 1;
    GzipCsv ops((dir/"ops.csv.gz").string()), bins((dir/"window_bins.csv.gz").string());
    bool has_op = ops.next(), has_bin = bins.next();
    std::ofstream out(argv[2]);
    if (!out) throw std::runtime_error("cannot write output");
    out << "scenario,mode,rep,window,start_ns,window_events,largest_component_id,largest_component_lps,largest_component_events,partial\n";
    std::vector<Op> window_ops;
    std::vector<std::uint64_t> states, weights(n), component_weights(n);
    std::vector<unsigned> sizes(n);
    long double weighted_bound = 0, total_events = 0, merged_events = 0, share_sum = 0;
    std::uint64_t nonempty = 0;
    for (std::int64_t window = 0; window*length < end; ++window) {
      std::fill(weights.begin(),weights.end(),0); window_ops.clear(); states.clear();
      while (has_bin && std::stoll(bins.fields.at(1)) == window) {
        weights.at(std::stoul(bins.fields.at(0))) += std::stoull(bins.fields.at(2)); has_bin = bins.next();
      }
      while (has_op && std::stoll(ops.fields.at(0))/length == window) {
        Op op{}; op.lp=std::stoul(ops.fields.at(1));
        if (op.lp >= n) throw std::runtime_error("operation LP outside metadata");
        const auto& name = ops.fields.at(2);
        if (name != "create" && name != "apply" && name != "bsm") throw std::runtime_error("unknown operation");
        op.count = name == "bsm" ? 3 : 1;
        for (int i=0;i<op.count;++i) { op.states[i]=std::stoull(ops.fields.at(3+i)); states.push_back(op.states[i]); }
        window_ops.push_back(op); has_op=ops.next();
      }
      std::sort(states.begin(),states.end()); states.erase(std::unique(states.begin(),states.end()),states.end());
      DSU dsu(n+states.size());
      for (const auto& op : window_ops) for (int i=0;i<op.count;++i)
        dsu.join(op.lp,n+static_cast<unsigned>(std::lower_bound(states.begin(),states.end(),op.states[i])-states.begin()));
      std::fill(component_weights.begin(),component_weights.end(),0); std::fill(sizes.begin(),sizes.end(),0);
      for (unsigned lp=0;lp<n;++lp) { const auto root=dsu.find(lp); component_weights.at(root)+=weights[lp]; ++sizes.at(root); }
      const auto largest = std::max_element(component_weights.begin(),component_weights.end())-component_weights.begin();
      const auto events = std::accumulate(weights.begin(),weights.end(),std::uint64_t{0});
      const auto max_weight = component_weights[largest];
      out << argv[3] << ',' << argv[4] << ',' << rep << ',' << window << ',' << window*length << ',' << events << ',';
      if (events) out << largest;
      out << ',' << (events ? sizes[largest] : 0) << ',' << max_weight << ',' << ((window+1)*length>end ? 1 : 0) << '\n';
      if (events && (window+1)*length<=end) {
        weighted_bound += static_cast<long double>(events)*events/max_weight;
        total_events += events; merged_events += max_weight;
        share_sum += static_cast<long double>(max_weight)/events; ++nonempty;
      }
    }
    if (has_bin || has_op) throw std::runtime_error("unsorted trace or records beyond metadata cap");
    if (!out) throw std::runtime_error("output write failed");
    std::cout.precision(12);
    std::cout << nlohmann::json{{"scenario",argv[3]},{"mode",argv[4]},
      {"events",total_events},{"event_weighted_mean_bound",total_events ? weighted_bound/total_events : 0},
      {"event_weighted_mean_share",total_events ? merged_events/total_events : 0},
      {"mean_share",nonempty ? share_sum/nonempty : 0}}.dump() << '\n';
  } catch (const std::exception& e) { std::cerr << "strict_bound: " << e.what() << '\n'; return 1; }
}
