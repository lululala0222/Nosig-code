#include <doctest/doctest.h>
#include <thread>
#include <atomic>
#include <barrier>
#include <chrono>
#include <condition_variable>
#include "store/manager_store.hpp"
#include "store/globallock_store.hpp"
using namespace nosig;
TEST_CASE("P6 manager stores handle cross-shard BSM, forwarded applies, reuse and finalization") {
  for (int managers : {1,2,4}) {
    ManagerPairStore store(8,managers,{1.,false});
    std::atomic<unsigned> errors{0};
    std::barrier phase(8);
    std::vector<std::thread> threads;
    for (int w=0;w<8;++w) threads.emplace_back([&,w] {
      for (unsigned i=0;i<200;++i) {
        const auto base=(static_cast<std::uint64_t>(w)*200+i)*3;
        auto* a=store.create_pair(w,10,base,.95,0);
        auto* b=store.create_pair(w,10,base+1,.95,0);
        LocalOp acquire; acquire.acquire=true; acquire.to_memory=true;
        store.apply(w,{a,1},20,1,acquire); store.apply(w,{b,1},30,1,acquire);
        const auto outcome=store.bsm(w,{a,0},{b,0},10,2,.3,base+2);
        LocalOp left; left.measure=true; left.u_measure=.2;
        const auto first=store.apply(w,{a,1},20,3,left);
        LocalOp right=left; right.correct=true; right.bsm_outcome=outcome; right.deliver=true;
        const auto last=store.apply(w,{b,1},30,3,right);
        if (first.finalized || !last.finalized) ++errors;
        phase.arrive_and_wait();
        store.barrier_phase(w);
        phase.arrive_and_wait();
      }
    });
    for (auto& t:threads) t.join();
    CHECK(store.instrumentation()["allocated_pair_states"]==managers*1024);
    CHECK(errors==0); CHECK(store.live_pairs()==0);
    CHECK(store.totals().finalized==1600); CHECK(store.totals().delivered_pairs==1600);
  }
}

TEST_CASE("P6 manager deferred totals and live nodes match globallock at every barrier") {
  for (int managers:{1,2,4}) {
    ManagerPairStore managed(3,managers,{1.,false});
    GlobalLockPairStore global(3,{1.,false});
    for (unsigned round=0;round<40;++round) {
      for (PairStore* store:std::vector<PairStore*>{&managed,&global}) {
        auto* a=store->create_pair(0,10,round*3,.95,0);
        auto* b=store->create_pair(1,10,round*3+1,.95,0);
        LocalOp acquire; acquire.acquire=true; acquire.to_memory=true;
        store->apply(0,{a,1},20,1,acquire); store->apply(1,{b,1},30,1,acquire);
        if (round%2) {
          // A BSM can itself produce an already-finalized root: both outer
          // owners discarded before the hub consumed its two qubits.
          LocalOp discard; discard.discard=true;
          store->apply(0,{a,1},20,2,discard); store->apply(1,{b,1},30,2,discard);
          store->bsm(2,{a,0},{b,0},10,3,.3,round*3+2);
        } else {
          const auto outcome=store->bsm(2,{a,0},{b,0},10,2,.3,round*3+2);
          LocalOp measure; measure.measure=true; measure.deliver=true; measure.u_measure=.2;
          store->apply(0,{a,1},20,3,measure);
          measure.correct=true; measure.bsm_outcome=outcome;
          store->apply(1,{b,1},30,3,measure);
        }
        // Retired roots and forwarding ancestors must still be allocated here.
        CHECK(store->totals().finalized==round);
        CHECK(store->live_pairs()==3);
        for (int w=0;w<3;++w) store->barrier_phase(w);
      }
      const auto a=managed.totals(),b=global.totals();
      CHECK(a.finalized==round+1); CHECK(a.finalized==b.finalized);
      CHECK(a.delivered_pairs==b.delivered_pairs); CHECK(a.delivered_both==b.delivered_both);
      CHECK(a.sifted_bits==b.sifted_bits); CHECK(a.sifted_errors==b.sifted_errors);
      CHECK(a.fidelity_sum==doctest::Approx(b.fidelity_sum));
      CHECK(managed.live_pairs()==global.live_pairs()); CHECK(managed.live_pairs()==0);
    }
  }
}

TEST_CASE("P6 shared outer owners race BSM transfer and historical-handle finalization") {
  constexpr int workers=6, rounds=300;
  ManagerPairStore store(workers,4,{1.,false});
  std::barrier phase(workers);
  PairState *a=nullptr,*b=nullptr;
  std::atomic<unsigned> finalized{0};
  std::vector<std::thread> threads;
  for (int w=0;w<workers;++w) threads.emplace_back([&,w] {
    for (int i=0;i<rounds;++i) {
      if (w==0) {
        // Hints 2 and 9 hash to shards 2 and 3. Both outer owners share the
        // exact pairs that worker zero reserves/transfers, rather than private pairs.
        a=store.create_pair_near(w,10,3*i,.95,0,2);
        b=store.create_pair_near(w,10,3*i+1,.95,0,9);
        LocalOp acquire; acquire.acquire=true; acquire.to_memory=true;
        store.apply(w,{a,1},20,1,acquire); store.apply(w,{b,1},30,1,acquire);
      }
      phase.arrive_and_wait();
      if (w==0) store.bsm(w,{a,0},{b,0},10,2,.3,3*i+2);
      if (w==1 || w==2) {
        LocalOp op;
        for (int j=0;j<8;++j) store.apply(w,{w==1?a:b,1},w==1?20:30,3+j,op);
      }
      // Other request streams keep all managers busy while the shared pair moves.
      if (w>=3) {
        auto* p=store.create_pair_near(w,100+w,100000+i*workers+w,.95,0,w);
        LocalOp discard; discard.discard=true;
        store.apply(w,{p,0},100+w,1,discard); store.apply(w,{p,1},100+w,1,discard);
      }
      phase.arrive_and_wait();
      if (w==1 || w==2) {
        LocalOp op; op.discard=true;
        if (store.apply(w,{w==1?a:b,1},w==1?20:30,20,op).finalized) ++finalized;
      }
      phase.arrive_and_wait();
      store.barrier_phase(w);
      phase.arrive_and_wait();
    }
  });
  for (auto& t:threads) t.join();
  CHECK(finalized==rounds); CHECK(store.totals().finalized==rounds*4);
  CHECK(store.live_pairs()==0);
  CHECK(store.instrumentation()["manager_bsm_cross"]==rounds);
}

#ifdef NOSIG_TEST_HOOKS
TEST_CASE("P6 disjoint shard transactions overlap and pending reservations permit unrelated requests") {
  ManagerPairStore store(6,4,{1.,false});
  PairState* p[4]; const lp_id_t hints[]={0,1,2,9};
  for (int i=0;i<4;++i) p[i]=store.create_pair_near(0,10,10+i,.95,0,hints[i]);
  std::mutex mutex; std::condition_variable cv;
  int reserved=0; bool release=false;
  store.transaction_probe([&](int,int) {
    std::unique_lock lock(mutex); ++reserved; cv.notify_all();
    // A bounded wait makes a regression fail instead of hanging the test suite.
    cv.wait_for(lock,std::chrono::seconds(5),[&] { return release; });
  });
  std::thread first([&] { store.bsm(0,{p[0],0},{p[1],0},10,1,.3,100); });
  std::thread second([&] { store.bsm(1,{p[2],0},{p[3],0},10,1,.3,101); });
  bool overlap;
  { std::unique_lock lock(mutex); overlap=cv.wait_for(lock,std::chrono::seconds(3),[&] { return reserved==2; }); }
  CHECK(overlap);
  std::atomic<bool> unrelated{false},outer{false},outer_started{false};
  // This owner queues against a reserved root and later follows its transferred handle.
  std::thread waiting([&] { outer_started=true; cv.notify_all(); LocalOp op; store.apply(2,{p[3],1},10,2,op); outer=true; });
  std::thread independent([&] {
    for (int m=0;m<4;++m) {
      auto* q=store.create_pair_near(3,20,200+m,.95,0,hints[m]);
      LocalOp op; op.discard=true;
      store.apply(3,{q,0},20,1,op); store.apply(3,{q,1},20,1,op);
    }
    unrelated=true; cv.notify_all();
  });
  bool served;
  { std::unique_lock lock(mutex); served=cv.wait_for(lock,std::chrono::seconds(2),[&] { return unrelated.load() && outer_started.load(); });
    CHECK_FALSE(outer.load());
    release=true; cv.notify_all(); }
  CHECK(served);
  first.join(); second.join(); waiting.join(); independent.join();
  CHECK(outer);
  // Finalize both merged states concurrently through all four old handles.
  std::vector<std::thread> finish;
  std::atomic<unsigned> finalized{0};
  for (int i=0;i<4;++i) finish.emplace_back([&,i] {
    LocalOp op; op.discard=true;
    if (store.apply(i,{p[i],1},10,3,op).finalized) ++finalized;
  });
  for (auto& t:finish) t.join();
  CHECK(finalized==2);
  for (int w=0;w<6;++w) store.barrier_phase(w);
  CHECK(store.live_pairs()==0); CHECK(store.totals().finalized==6);
}
#endif
