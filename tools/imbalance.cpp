// E2: deterministic placements from a pilot, 10 ms LP rows, and 100 ms thread imbalance.
#include <algorithm>
#include <array>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <numeric>
#include <sstream>
#include <tuple>
#include <nlohmann/json.hpp>
#include "core/rng.hpp"
#include "trace_csv.hpp"
using namespace nosig;
using namespace nosig::analysis;
namespace {
struct LP { std::array<std::string,7> fields; int region; double longitude; };
using Loads = std::vector<std::uint64_t>;
using Map = std::vector<unsigned>;
Map geo(const std::vector<LP>& lps, unsigned threads) {
  std::vector<unsigned> order(lps.size()); std::iota(order.begin(),order.end(),0);
  std::sort(order.begin(),order.end(),[&](auto a,auto b) {
    return std::tie(lps[a].region,lps[a].longitude,a) < std::tie(lps[b].region,lps[b].longitude,b);
  });
  Map map(lps.size());
  // Boundary floor(t*N/T): deterministic equal-count contiguous blocks (difference <= 1).
  for (unsigned t=0;t<threads;++t)
    for (auto i=t*lps.size()/threads;i<(t+1)*lps.size()/threads;++i) map[order[i]]=t;
  return map;
}
Map oracle(const Loads& totals, unsigned threads) {
  std::vector<unsigned> order(totals.size()); std::iota(order.begin(),order.end(),0);
  std::sort(order.begin(),order.end(),[&](auto a,auto b) { return totals[a] != totals[b] ? totals[a]>totals[b] : a<b; });
  Map map(totals.size()); Loads loads(threads);
  for (auto lp : order) { const auto t=std::min_element(loads.begin(),loads.end())-loads.begin(); map[lp]=t; loads[t]+=totals[lp]; }
  return map;
}
Map anneal(Map map, const Loads& totals, unsigned threads) {
  Loads loads(threads);
  for (unsigned lp=0;lp<map.size();++lp) loads[map[lp]]+=totals[lp];
  const double mean=static_cast<double>(std::accumulate(totals.begin(),totals.end(),std::uint64_t{0}))/threads;
  if (!mean) return map;
  auto energy = [&] { double sum=0; for (auto load:loads) { const double x=load/mean; sum+=x*x; } return sum; };
  auto best=map; double current=energy(), best_energy=current;
  Rng rng(1,rng_stream::kPlacementSA);
  constexpr unsigned steps=50000;
  for (unsigned step=0;step<steps;++step) {
    const auto a=rng.below(map.size());
    const auto b=rng.below(map.size());
    const double u=rng.uniform();
    const auto ta=map[a],tb=map[b]; if (ta==tb) continue;
    const double x=static_cast<double>(loads[ta])/mean,y=static_cast<double>(loads[tb])/mean;
    const double dx=(static_cast<double>(totals[b])-static_cast<double>(totals[a]))/mean;
    const double delta=2*dx*(x-y+dx);
    const double temperature=std::exp(std::log(.001)*step/(steps-1));
    if (delta<=0 || u<std::exp(-delta/temperature)) {
      loads[ta]=loads[ta]-totals[a]+totals[b]; loads[tb]=loads[tb]-totals[b]+totals[a];
      std::swap(map[a],map[b]); current+=delta;
      if (current<best_energy) { best=map; best_energy=current; }
    }
  }
  return best;
}
}
int main(int argc,char** argv) {
  if (argc<3 || argc>4) { std::cerr << "usage: imbalance TRACE_DIR OUTPUT_DIR [REP]\n"; return 2; }
  try {
    const std::filesystem::path dir(argv[1]), output(argv[2]); std::filesystem::create_directories(output);
    nlohmann::json meta; std::ifstream input(dir/"trace.json"); input>>meta;
    const auto n=meta.at("num_lps").get<unsigned>();
    const auto end=meta.at("sim_time_ns").get<std::int64_t>();
    if (meta.at("bin_ns").get<std::int64_t>() != 10'000'000) throw std::runtime_error("E2 requires 10 ms LP bins");
    const auto rep=argc==4 ? std::stoul(argv[3]) : 1;
    std::vector<LP> lps(n); std::vector<bool> seen(n);
    std::ifstream info(dir/"lps.csv"); std::string line; std::getline(info,line);
    while (std::getline(info,line)) {
      std::istringstream row(line); LP lp;
      for (auto& field:lp.fields) std::getline(row,field,',');
      const auto id=std::stoul(lp.fields[0]);
      if (id>=n || seen[id]) throw std::runtime_error("duplicate or invalid LP metadata");
      lp.region=std::stoi(lp.fields[2]); lp.longitude=std::stod(lp.fields[5]); lps[id]=lp; seen[id]=true;
    }
    if (std::find(seen.begin(),seen.end(),false)!=seen.end()) throw std::runtime_error("missing LP metadata");
    Loads totals(n);
    { GzipCsv bins((dir/"lp_bins.csv.gz").string());
      while (bins.next()) totals.at(std::stoul(bins.fields.at(0)))+=std::stoull(bins.fields.at(2)); }
    std::ofstream pilot(output/"E2_M_long_oracle_load.csv"); pilot << "lp,events\n";
    for (unsigned lp=0;lp<n;++lp) pilot << lp << ',' << totals[lp] << '\n';
    constexpr std::array<unsigned,3> thread_counts={4,8,16};
    constexpr std::array<const char*,3> names={"static-geo","static-sa","static-oracle"};
    const auto bins100=static_cast<std::size_t>((end+99'999'999)/100'000'000);
    std::array<std::array<Map,3>,3> maps;
    std::array<std::array<Loads,3>,3> loads;
    for (unsigned i=0;i<3;++i) {
      if (thread_counts[i]>n) throw std::runtime_error("fewer LPs than threads");
      maps[i][0]=geo(lps,thread_counts[i]); maps[i][1]=anneal(maps[i][0],totals,thread_counts[i]); maps[i][2]=oracle(totals,thread_counts[i]);
      for (auto& load:loads[i]) load.resize(bins100*thread_counts[i]);
    }
    std::ofstream out(output/"E2_M_long.csv");
    out << "scenario,rep,thread_count,bin,start_ms,lp,kind,region,index_in_region,lat_deg,lon_deg,role,events,thread_geo,thread_sa,thread_oracle\n";
    GzipCsv bins((dir/"lp_bins.csv.gz").string());
    while (bins.next()) {
      const auto lp=std::stoul(bins.fields.at(0)); const auto bin=std::stoull(bins.fields.at(1)); const auto events=std::stoull(bins.fields.at(2));
      for (unsigned i=0;i<3;++i) {
        out << "C528," << rep << ',' << thread_counts[i] << ',' << bin << ',' << bin*10 << ',';
        for (const auto& field:lps.at(lp).fields) out << field << ',';
        out << events;
        for (unsigned placement=0;placement<3;++placement) {
          const auto thread=maps[i][placement][lp]; out << ',' << thread;
          loads[i][placement].at((bin/10)*thread_counts[i]+thread)+=events;
        }
        out << '\n';
      }
    }
    std::ofstream summary(output/"E2_imbalance.csv");
    summary << "scenario,rep,thread_count,placement,bin,start_ms,events,max_thread_events,max_mean\n";
    summary.precision(12);
    nlohmann::json medians=nlohmann::json::array();
    for (unsigned i=0;i<3;++i) for (unsigned p=0;p<3;++p) {
      const auto threads=thread_counts[i]; std::vector<double> ratios;
      for (std::size_t bin=0;bin<bins100;++bin) {
        const auto begin=loads[i][p].begin()+bin*threads;
        const auto total=std::accumulate(begin,begin+threads,std::uint64_t{0});
        const auto maximum=*std::max_element(begin,begin+threads);
        const double ratio=total ? static_cast<double>(maximum)*threads/total : 0;
        summary << "C528," << rep << ',' << threads << ',' << names[p] << ',' << bin << ',' << bin*100 << ',' << total << ',' << maximum << ',' << ratio << '\n';
        if (total) ratios.push_back(ratio);
      }
      std::sort(ratios.begin(),ratios.end());
      const auto size=ratios.size(); const double median=size ? (ratios[(size-1)/2]+ratios[size/2])/2 : 0;
      medians.push_back({{"threads",threads},{"placement",names[p]},{"median_max_mean",median},{"nonempty_bins",size}});
    }
    if (!out || !pilot || !summary) throw std::runtime_error("output write failed");
    std::cout << medians.dump(2) << '\n';
  } catch (const std::exception& e) { std::cerr << "imbalance: " << e.what() << '\n'; return 1; }
}
