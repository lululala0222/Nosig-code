#include "store/manager_store.hpp"
#include <algorithm>
#include <cassert>
#include "engine/affinity.hpp"
namespace nosig {
namespace {
void spin(unsigned& n) { cpu_relax(); if ((++n & 4095) == 0) std::this_thread::yield(); }
std::uint64_t hash_uid(std::uint64_t x) {
  x ^= x >> 30; x *= 0xbf58476d1ce4e5b9ull;
  x ^= x >> 27; x *= 0x94d049bb133111ebull; return x ^ (x >> 31);
}
}
ManagerPairStore::ManagerPairStore(int workers,int managers,StoreParams p,std::vector<int> cpus)
  : workers_(workers), count_(managers), params_(p), cpus_(std::move(cpus)),
    rings_(std::make_unique<Ring[]>(workers*managers)), managers_(managers), waits_(workers),
    bsm_gates_(std::make_unique<std::mutex[]>(managers)) {
  if (workers < 1 || managers < 1) throw std::invalid_argument("manager store needs positive workers and shards");
  for (auto& m:managers_) { m.scratch.reserve(16);m.returned.reserve(4096);m.finalized.reserve(4096); }
  try {
    for (int m=0;m<count_;++m) threads_.emplace_back([this,m] {
      try { if (!cpus_.empty()) pin_current_thread(cpus_.at(m)); }
      catch (...) { std::lock_guard lock(startup_mutex_); startup_error_=std::current_exception(); }
      started_.fetch_add(1,std::memory_order_release);
      serve(m);
    });
    unsigned spin_count=0;
    while (started_.load(std::memory_order_acquire)!=count_) spin(spin_count);
    if (startup_error_) std::rethrow_exception(startup_error_);
  } catch (...) {
    stop_.store(true,std::memory_order_release);
    for (auto& t:threads_) t.join();
    throw;
  }
}
ManagerPairStore::~ManagerPairStore() {
  stop_.store(true,std::memory_order_release);
  for (auto& t:threads_) t.join();
}
ManagerPairStore::Reply ManagerPairStore::request(int w,int m,const Request& req) {
  auto& ring=rings_[m*workers_+w]; auto& slot=ring.slots[ring.write%2];
  assert(slot.state.load(std::memory_order_acquire)==0);
  slot.request=req; slot.reply=Reply{};
  const auto start=req.kind==Kind::Flush ? PhaseClock::time_point{} : waits_[w].begin();
  slot.state.store(1,std::memory_order_release);
  unsigned spin_count=0;
  while (slot.state.load(std::memory_order_acquire)!=2) spin(spin_count);
  if (req.kind!=Kind::Flush) waits_[w].end(start);
  auto result=slot.reply; slot.state.store(0,std::memory_order_release); ++ring.write;
  if (result.error) std::rethrow_exception(result.error);
  return result;
}
int ManagerPairStore::route(PairState* s) const {
  if (count_==1) return 0;
  std::shared_lock lock(directory_mutex_); return directory_.at(s).manager;
}
ManagerPairStore::Reply ManagerPairStore::routed(int w,Request req) {
  int m=route(req.a.pair);
  for (;;) { auto reply=request(w,m,req); if (reply.redirect<0) return reply; m=reply.redirect; }
}
void ManagerPairStore::serve(int m) {
  std::size_t cursor=0;
  while (!stop_.load(std::memory_order_acquire)) {
    bool served=false;
    // Scan from the ring after the last served ring: round-robin service, no timestamps.
    for (int i=0;i<workers_;++i) {
      const auto w=(cursor+i)%workers_; auto& ring=rings_[m*workers_+w]; auto& slot=ring.slots[ring.read%2];
      if (slot.state.load(std::memory_order_acquire)!=1) continue;
      bool done=true;
      try { done=execute(m,slot.request,slot.reply); } catch (...) { slot.reply.error=std::current_exception(); }
      if (!done) continue; // a reserved state waits; its manager keeps serving other rings
      slot.state.store(2,std::memory_order_release); ++ring.read; cursor=(w+1)%workers_; served=true; break;
    }
    if (!served) cpu_relax();
  }
}
PairState* ManagerPairStore::allocate(int m,std::uint64_t uid) {
  auto& state=managers_[m];
  if (!state.pool.has_free()) {
    std::lock_guard lock(state.returns_mutex);
    for (auto* p:state.returned) state.pool.give_free(p);
    state.returned.clear();
  }
  if (!state.pool.has_free()) ++state.slabs;
  auto* s=state.pool.allocate_uncounted(); s->uid=uid; ++state.live;
  if (count_>1) { std::unique_lock lock(directory_mutex_); directory_[s]={m,false,m}; }
  return s;
}
void ManagerPairStore::finalize(int m,PairState* s) {
  auto& state=managers_[m]; const auto o=pair_ops::observe(*s); auto& t=state.totals;
  ++t.finalized; t.sifted_bits+=o.sifted; t.sifted_errors+=o.error;
  t.delivered_pairs+=o.delivered; t.delivered_both+=o.delivered_both;
  if (o.delivered) t.fidelity_sum+=o.fidelity;
  state.scratch.clear(); state.scratch.push_back(s);
  while (!state.scratch.empty()) {
    auto* p=state.scratch.back(); state.scratch.pop_back();
    for (auto* parent:p->parent) if (parent) state.scratch.push_back(parent);
    int home=m;
    if (count_>1) { std::shared_lock lock(directory_mutex_);home=directory_.at(p).allocation_home; }
    if (home==m) state.pool.give_free(p);
    else {
      auto& recipient=managers_[home]; std::lock_guard lock(recipient.returns_mutex);
      recipient.returned.push_back(p);
    }
    --state.live;
  }
}
bool ManagerPairStore::execute(int m,const Request& req,Reply& reply) {
  if (req.kind==Kind::Flush) {
    auto& pending=managers_[m].finalized;
    for (auto* root:pending) finalize(m,root);
    pending.clear();
    return true;
  }
  if (req.kind==Kind::Create) {
    auto* s=allocate(m,req.uid); s->rho=werner(req.value);
    for (auto& e:s->ep) { e.owner=req.caller; e.last_update=req.now; }
    reply.pair=s; return true;
  }
  if (count_>1) {
    std::shared_lock lock(directory_mutex_); const auto r=directory_.at(req.a.pair);
    if (r.manager!=m) { reply.redirect=r.manager; return true; }
    if (r.reserved && req.kind!=Kind::Transfer && req.kind!=Kind::Merge) return false;
  }
  // This manager owns req.a, so it may read its forwarding fields. Forwarding never
  // entitles a manager to read another manager's state: return a new opaque handle.
  if (req.kind==Kind::Apply || req.kind==Kind::Reserve) {
    auto q=req.a;
    if (auto* next=q.pair->forward.load()) {
      reply.live={next,q.pair->forward_qubit}; reply.outcome=1; return true;
    }
    if (req.kind==Kind::Reserve) {
      if (count_>1) { std::unique_lock lock(directory_mutex_); directory_.at(q.pair).reserved=true; }
      reply.live=q; reply.redirect=-1; return true;
    }
    reply.local=pair_ops::apply_local(*q.pair,q.qubit,req.caller,req.now,req.op,params_);
    if (reply.local.finalized) managers_[m].finalized.push_back(q.pair);
    return true;
  }
  if (req.kind==Kind::Transfer) {
    // The source alone traverses its tree. Reservation blocks all accesses to it.
    // Release directory publication is the handover: the source never touches it again.
    auto& stack=managers_[m].scratch; stack.clear(); stack.push_back(req.a.pair);
    std::unique_lock lock(directory_mutex_);
    while (!stack.empty()) {
      auto* p=stack.back(); stack.pop_back(); directory_.at(p).manager=req.target; directory_.at(p).reserved=true;
      for (auto* parent:p->parent) if (parent) stack.push_back(parent);
    }
    return true;
  }
  assert(req.kind==Kind::Merge);
  // All historical nodes in each tree have the root's manager. Both gates (or
  // the single local gate) are held, so following either chain is local and stable.
  const auto a = resolve(req.a);
  const auto b = resolve(req.b);
  auto* merged=allocate(m,req.uid);
  const auto out=pair_ops::bsm_merge(*a.pair,a.qubit,*b.pair,b.qubit,*merged,req.caller,req.now,req.value,params_);
  if (count_>1 && req.unreserve) {
    std::unique_lock lock(directory_mutex_);
    // Unreserve the complete transferred trees, including historical handles.
    auto& stack=managers_[m].scratch; stack.clear(); stack.push_back(req.a.pair); stack.push_back(req.b.pair);
    while (!stack.empty()) {
      auto* p=stack.back(); stack.pop_back(); directory_.at(p).reserved=false;
      for (auto* parent:p->parent) if (parent) stack.push_back(parent);
    }
  }
  reply.outcome=out.outcome;
  if (out.finalized) managers_[m].finalized.push_back(merged);
  return true;
}
PairState* ManagerPairStore::create_pair(int w,lp_id_t owner,std::uint64_t uid,double f0,sim_time_t now) {
  Request req; req.kind=Kind::Create; req.caller=owner; req.uid=uid; req.value=f0; req.now=now;
  return request(w,hash_uid(uid)%count_,req).pair;
}
PairState* ManagerPairStore::create_pair_near(int w,lp_id_t owner,std::uint64_t uid,double f0,sim_time_t now,lp_id_t hub) {
  Request req; req.kind=Kind::Create; req.caller=owner; req.uid=uid; req.value=f0; req.now=now;
  return request(w,hash_uid(hub)%count_,req).pair;
}
LocalResult ManagerPairStore::apply(int w,QubitRef q,lp_id_t caller,sim_time_t now,const LocalOp& op) {
  Request req; req.kind=Kind::Apply; req.a=q; req.caller=caller; req.now=now; req.op=op;
  for (;;) { auto reply=routed(w,req); if (!reply.outcome) return reply.local; req.a=reply.live; }
}
int ManagerPairStore::bsm(int w,QubitRef a,QubitRef b,lp_id_t caller,sim_time_t now,double u,std::uint64_t uid) {
  if (count_==1) {
    Request req; req.kind=Kind::Merge; req.a=a; req.b=b; req.caller=caller; req.now=now; req.value=u; req.uid=uid;
    ++waits_[w].local_bsms;
    return request(w,0,req).outcome;
  }
  // Acquire gates for the handles' current managers in ascending order. Recheck
  // after waiting: another transaction may have moved either whole tree downwards.
  // Each failed recheck strictly lowers a handle's shard, bounding retries. No
  // manager takes gates or waits for another manager; applies reserve nothing.
  std::unique_lock<std::mutex> low,high;
  int ma,mb,target;
  for (;;) {
    { std::shared_lock lock(directory_mutex_); ma=directory_.at(a.pair).manager; mb=directory_.at(b.pair).manager; }
    target=std::min(ma,mb);
    const auto start=waits_[w].begin();
    low=std::unique_lock(bsm_gates_[target]);
    if (ma!=mb) high=std::unique_lock(bsm_gates_[std::max(ma,mb)]);
    waits_[w].end(start);
    bool unchanged;
    { std::shared_lock lock(directory_mutex_); unchanged=directory_.at(a.pair).manager==ma && directory_.at(b.pair).manager==mb; }
    if (unchanged) break;
    if (high.owns_lock()) high.unlock();
    low.unlock();
  }
  if (ma==mb) {
    ++waits_[w].local_bsms;
    Request req; req.kind=Kind::Merge; req.a=a; req.b=b; req.caller=caller;
    req.now=now; req.value=u; req.uid=uid;
    return request(w,ma,req).outcome;
  }
  ++waits_[w].cross_bsms;
  const auto reserve=[&](QubitRef q) {
    Request req; req.kind=Kind::Reserve; req.a=q;
    for (;;) { auto reply=routed(w,req); if (!reply.outcome) return reply.live; req.a=reply.live; }
  };
  a=reserve(a); b=reserve(b); assert(a.pair!=b.pair);
#ifdef NOSIG_TEST_HOOKS
  if (transaction_probe_) transaction_probe_(std::min(ma,mb),std::max(ma,mb));
#endif
  Request move; move.kind=Kind::Transfer; move.a=ma>mb?a:b; move.target=target;
  request(w,std::max(ma,mb),move);
  Request merge; merge.kind=Kind::Merge; merge.a=a; merge.b=b; merge.caller=caller;
  merge.now=now; merge.value=u; merge.uid=uid; merge.unreserve=true;
  return request(w,target,merge).outcome;
}
void ManagerPairStore::barrier_phase(int w) {
  // Phase A has finished for every worker. Exactly one flush per manager per
  // round, acknowledged after observation and recycling; phase B joins workers.
  Request flush; flush.kind=Kind::Flush;
  for (int m=w;m<count_;m+=workers_) request(w,m,flush);
}
ObsTotals ManagerPairStore::totals() const {
  ObsTotals t;
  for (const auto& m:managers_) {
    t.finalized+=m.totals.finalized; t.sifted_bits+=m.totals.sifted_bits; t.sifted_errors+=m.totals.sifted_errors;
    t.delivered_pairs+=m.totals.delivered_pairs; t.delivered_both+=m.totals.delivered_both; t.fidelity_sum+=m.totals.fidelity_sum;
  }
  return t;
}
std::uint64_t ManagerPairStore::live_pairs() const {
  std::int64_t n=0; for (const auto& m:managers_) n+=m.live; return static_cast<std::uint64_t>(n);
}
nlohmann::json ManagerPairStore::instrumentation() const {
  std::uint64_t states=0;for (const auto& m:managers_) states+=1024*m.slabs;
  std::uint64_t local=0,cross=0;
  for (const auto& w:waits_) { local+=w.local_bsms; cross+=w.cross_bsms; }
  return {{"manager_threads",count_},{"manager_cpus",cpus_},{"allocated_pair_states",states},
          {"manager_bsm_local",local},{"manager_bsm_cross",cross}};
}
} // namespace nosig
