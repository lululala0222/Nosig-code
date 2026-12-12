#pragma once
#include <memory>
#include <map>
#include <array>
#include <vector>
#include "engine/radix_queue.hpp"
#include "engine/lp.hpp"
namespace nosig {
class SerialEngine final : public EventSink {
 public:
  explicit SerialEngine(bool legacy=false,bool pilot=false) : legacy_(legacy),pilot_(pilot) { heap_.reserve(65536); }
  void push(const Event&) override;
  void run(std::vector<std::unique_ptr<Lp>>&,LpContext&,sim_time_t end);
  std::uint64_t pending_arrivals() const;
  std::uint64_t events() const { return events_; }
  double wall_s() const { return wall_s_; }
  std::vector<std::array<std::uint64_t,3>> pairing_counts() const {
    std::vector<std::array<std::uint64_t,3>> rows;
    for (const auto& [key,n]:pairing_) rows.push_back({key.first,key.second,n});
    return rows;
  }
 private:
  bool legacy_,pilot_;
  EventHeap heap_;
  RadixEventQueue radix_;
  std::map<std::pair<lp_id_t,lp_id_t>,std::uint64_t> pairing_;
  std::uint64_t events_=0;
  double wall_s_=0;
};
} // namespace nosig
