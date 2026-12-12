// Measure placement alone from a complete pilot, excluding plan and simulation.
#include <chrono>
#include <iostream>
#include "core/config.hpp"
#include "engine/scheduler.hpp"
using namespace nosig;
int main(int argc,char** argv) {
  if (argc!=4) return 2;
  const auto config=load_config(argv[1]);
  const auto plan=ContactPlan::make(config,1);
  const int workers=std::stoi(argv[3]);
  nlohmann::json times=nlohmann::json::array();
  for (int i=0;i<2;++i) {
    const auto start=std::chrono::steady_clock::now();
    Scheduler placement(SchedKind::StaticSa,workers,plan,config.engine,argv[2]);
    const double seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
    times.push_back(seconds);
    std::size_t assigned=0;
    for (int w=0;w<workers;++w) assigned+=placement.placement(w).size();
    if (assigned!=static_cast<std::size_t>(config.num_satellites()+config.num_stations())) return 1;
  }
  std::cout<<nlohmann::json{{"config",config.name},{"workers",workers},{"placement_setup_s",times}}.dump()<<'\n';
}
