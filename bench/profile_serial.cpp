// Development-only sampled serial profile. It preserves the model's exact decisions.
#include <chrono>
#include <iostream>
#include "engine/radix_queue.hpp"
#include "model/world.hpp"
#include "store/serial_store.hpp"
using namespace nosig;
namespace {
using Clock=std::chrono::steady_clock;
struct Sample {
  std::uint64_t n=0;double s=0;
  Clock::time_point begin() { return (++n%64)==0 ? Clock::now() : Clock::time_point{}; }
  void end(Clock::time_point t) { if (n%64==0) s+=64*std::chrono::duration<double>(Clock::now()-t).count(); }
};
struct Store final : PairStore {
  SerialPairStore serial;
  Sample create_time,apply_time,bsm_time;
  explicit Store(StoreParams p):serial(p){}
  PairState* create_pair(int w,lp_id_t o,std::uint64_t uid,double f,sim_time_t t) override {
    auto start=create_time.begin();auto* r=serial.create_pair(w,o,uid,f,t);create_time.end(start);return r;
  }
  LocalResult apply(int w,QubitRef q,lp_id_t o,sim_time_t t,const LocalOp& op) override {
    auto start=apply_time.begin();auto r=serial.apply(w,q,o,t,op);apply_time.end(start);return r;
  }
  int bsm(int w,QubitRef a,QubitRef b,lp_id_t o,sim_time_t t,double u,std::uint64_t uid) override {
    auto start=bsm_time.begin();auto r=serial.bsm(w,a,b,o,t,u,uid);bsm_time.end(start);return r;
  }
  ObsTotals totals() const override{return serial.totals();}
  std::uint64_t live_pairs() const override{return serial.live_pairs();}
};
template<class Queue> struct Sink final : EventSink {
  Queue queue;Sample pushes;
  void push(const Event& e) override {auto t=pushes.begin();queue.push(e);pushes.end(t);}
};
template<class Queue> void run(const Config& c) {
  auto plan=ContactPlan::make(c,1);Sink<Queue> sink;Store store({c.station.t2_s,true});
  LpContext ctx{&sink,&store,0,nullptr};World world(c,plan,1,ctx);
  Sample pops;std::array<Sample,kNumEventTypes> handlers;
  const auto begin=Clock::now();
  while(!sink.queue.empty()) {
    auto t=pops.begin();
    if(sink.queue.min_time()>=plan.sim_time_ns()) { pops.end(t);break; }
    const auto e=sink.queue.pop();pops.end(t);
    auto& category=handlers[static_cast<int>(e.type)];t=category.begin();
    world.lps[e.dst]->handle(e,ctx);category.end(t);
  }
  nlohmann::json j={{"wall_s",std::chrono::duration<double>(Clock::now()-begin).count()},
    {"heap_push_s",sink.pushes.s},{"heap_pop_s",pops.s},{"store_create_s",store.create_time.s},
    {"store_apply_s",store.apply_time.s},{"store_bsm_s",store.bsm_time.s}};
  for(int i=0;i<kNumEventTypes;++i)j["handlers"][to_string(static_cast<EventType>(i))]={{"events",handlers[i].n},{"inclusive_s",handlers[i].s}};
  std::cout<<j.dump()<<'\n';
}
}
int main(int argc,char** argv) {
  if(argc<2 || argc>4)return 2;
  auto c=load_config(argv[1]);if(argc>2)c.sim_time_s=std::stod(argv[2]);
  if(argc>3 && std::string(argv[3])=="old")run<EventHeap>(c);else run<RadixEventQueue>(c);
}
