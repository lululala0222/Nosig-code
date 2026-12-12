#pragma once
#include <atomic>
#include <exception>
#include <memory>
#include <mutex>
#include <shared_mutex>
#include <thread>
#include <unordered_map>
#include <vector>
#ifdef NOSIG_TEST_HOOKS
#include <functional>
#endif
#include "core/instrument.hpp"
#include "store/pair_pool.hpp"
#include "store/pair_store.hpp"
namespace nosig {
// Workers treat PairState* as opaque handles. Only the current manager reads/writes state.
// A synchronous SPSC ring (capacity 2, at most one outstanding request) connects each
// worker to each manager. Round-robin service preserves the order within every ring.
class ManagerPairStore : public PairStore {
 public:
  ManagerPairStore(int workers, int managers, StoreParams, std::vector<int> cpus = {});
  ~ManagerPairStore() override;
  PairState* create_pair(int, lp_id_t, std::uint64_t, double, sim_time_t) override;
  PairState* create_pair_near(int, lp_id_t, std::uint64_t, double, sim_time_t, lp_id_t) override;
  LocalResult apply(int, QubitRef, lp_id_t, sim_time_t, const LocalOp&) override;
  int bsm(int, QubitRef, QubitRef, lp_id_t, sim_time_t, double, std::uint64_t) override;
  void barrier_phase(int) override;
  ObsTotals totals() const override;
  std::uint64_t live_pairs() const override;
  double wait_s(int w) const override { return waits_[w].seconds; }
  nlohmann::json instrumentation() const override;
#ifdef NOSIG_TEST_HOOKS
  // Install only while workers are stopped. Called after cross-shard reservation.
  void transaction_probe(std::function<void(int,int)> f) { transaction_probe_=std::move(f); }
#endif
 private:
  enum class Kind { Create, Apply, Reserve, Transfer, Merge, Flush };
  struct Request {
    Kind kind = Kind::Create;
    QubitRef a{}, b{};
    lp_id_t caller = kNoLp;
    sim_time_t now = 0;
    std::uint64_t uid = 0;
    double value = 0;
    LocalOp op{};
    int target = 0;
    bool unreserve = false;
  };
  struct Reply { PairState* pair = nullptr; QubitRef live{}; LocalResult local{}; int outcome = 0, redirect = -1; std::exception_ptr error; };
  struct Slot { Request request; Reply reply; std::atomic<unsigned> state{0}; };
  struct alignas(64) Ring { Slot slots[2]; std::size_t write = 0, read = 0; };
  struct alignas(64) Manager {
    PairPool pool{1024};
    ObsTotals totals;
    std::int64_t live = 0;
    std::uint64_t slabs = 1;
    std::vector<PairState*> scratch;
    std::vector<PairState*> finalized;
    std::mutex returns_mutex;
    std::vector<PairState*> returned; // retired states return to their allocating pool
  };
  struct Route { int manager; bool reserved = false; int allocation_home = 0; };
  struct alignas(64) Sample : WaitSample { std::uint64_t local_bsms=0, cross_bsms=0; };
  Reply request(int worker, int manager, const Request&);
  Reply routed(int worker, Request);
  int route(PairState*) const;
  void serve(int);
  bool execute(int, const Request&, Reply&);
  PairState* allocate(int, std::uint64_t);
  void finalize(int, PairState*);
  int workers_, count_;
  StoreParams params_;
  std::vector<int> cpus_;
  std::unique_ptr<Ring[]> rings_;
  std::vector<Manager> managers_;
  std::vector<Sample> waits_;
  std::vector<std::thread> threads_;
  std::atomic<bool> stop_{false};
  std::atomic<int> started_{0};
  std::exception_ptr startup_error_;
  std::mutex startup_mutex_;
  // Metadata only: never held while doing quantum work or awaiting a reply.
  mutable std::shared_mutex directory_mutex_;
  std::unordered_map<PairState*,Route> directory_;
  // Only BSMs sharing a manager coordinate. Lock in ascending shard order; managers
  // never acquire these gates, so a waiting coordinator cannot stop request service.
  std::unique_ptr<std::mutex[]> bsm_gates_;
#ifdef NOSIG_TEST_HOOKS
  std::function<void(int,int)> transaction_probe_;
#endif
};
class CentralPairStore final : public ManagerPairStore {
 public: CentralPairStore(int workers, StoreParams p, std::vector<int> cpus = {})
    : ManagerPairStore(workers,1,p,std::move(cpus)) {}
};
class ShardedPairStore final : public ManagerPairStore {
 public: ShardedPairStore(int workers,int shards,StoreParams p,std::vector<int> cpus = {})
    : ManagerPairStore(workers,shards,p,std::move(cpus)) {}
};
} // namespace nosig
