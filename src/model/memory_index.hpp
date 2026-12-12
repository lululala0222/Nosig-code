// Preallocated station indexes. Integer-key radix paths have at most 96 bits, independent
// of M; free-slot bitmap paths have at most six words for a uint32_t slot index.
#pragma once
#include <bit>
#include <cassert>
#include <cstdint>
#include <vector>
#include "core/types.hpp"
namespace nosig {
class MemoryIndex {
 public:
  using Index = std::uint32_t;
  static constexpr Index none = UINT32_MAX;
  explicit MemoryIndex(Index capacity) : capacity_(capacity), nodes_(capacity ? 2ull*capacity-1 : 0) {
    if (!capacity) return;
    for (Index i = capacity; i < nodes_.size(); ++i) spare_.push_back(i);
    std::size_t n = capacity;
    do {
      free_.emplace_back((n+63)/64, UINT64_MAX);
      if (n%64) free_.back().back() = (1ull<<(n%64))-1;
      n = free_.back().size();
    } while (n > 1);
    std::size_t table_size = 4;
    while (table_size < 4ull*capacity) table_size *= 2;
    table_.resize(table_size);
  }
  Index lowest_free() const {
    if (free_.empty() || !free_.back()[0]) return none;
    std::size_t bit = 0;
    for (std::size_t level = free_.size(); level-- > 0;)
      bit = 64*bit + std::countr_zero(free_[level][bit]);
    return static_cast<Index>(bit);
  }
  Index find(std::uint64_t uid) const {
    if (table_.empty()) return none;
    auto pos = hash(uid);
    while (table_[pos].slot != none) {
      if (table_[pos].uid == uid) return table_[pos].slot;
      pos = (pos+1)&(table_.size()-1);
    }
    return none;
  }
  // Equivalent to scanning all slots for min(stored_at, slot), excluding one partner.
  Index oldest_different(lp_id_t partner) const {
    if (root_ == none || nodes_[root_].uniform == partner) return none;
    auto n = root_;
    while (n >= capacity_) {
      const auto a = nodes_[n].child[0];
      n = nodes_[a].uniform == partner ? nodes_[n].child[1] : a;
    }
    return n;
  }
  void insert(Index slot, std::uint64_t uid, lp_id_t partner, sim_time_t time) {
    assert(slot == lowest_free());
    set_free(slot, false);
    auto pos = hash(uid);
    while (table_[pos].slot != none) pos = (pos+1)&(table_.size()-1);
    table_[pos] = {uid,slot};
    auto& leaf = nodes_[slot];
    leaf = Node{}; leaf.time = static_cast<std::uint64_t>(time); leaf.uniform = partner; leaf.uid = uid;
    if (root_ == none) { root_ = slot; return; }
    auto found = root_;
    while (found >= capacity_) found = nodes_[found].child[key_bit(slot,nodes_[found].bit)];
    const auto diff_time = leaf.time ^ nodes_[found].time;
    const int split = diff_time ? std::countl_zero(diff_time)
                               : 64 + std::countl_zero(slot ^ found);
    Index parent = none, sub = root_;
    while (sub >= capacity_ && nodes_[sub].bit < split) {
      parent = sub; sub = nodes_[sub].child[key_bit(slot,nodes_[sub].bit)];
    }
    const auto branch = spare_.back(); spare_.pop_back();
    auto& b = nodes_[branch]; b = Node{}; b.bit = split; b.parent = parent;
    const int side = key_bit(slot,split);
    b.child[side] = slot; b.child[1-side] = sub;
    leaf.parent = branch; nodes_[sub].parent = branch;
    replace(parent, sub, branch);
    refresh(branch, true);
  }
  void erase(Index slot) {
    const auto uid = nodes_[slot].uid;
    auto hole = hash(uid);
    while (table_[hole].slot != slot) hole = (hole+1)&(table_.size()-1);
    // Back-shift deletion avoids tombstone accumulation in long simulations.
    const auto mask = table_.size()-1;
    for (auto pos = (hole+1)&mask; table_[pos].slot != none; pos = (pos+1)&mask) {
      const auto home = hash(table_[pos].uid);
      if (((pos-home)&mask) >= ((pos-hole)&mask)) {
        table_[hole] = table_[pos]; hole = pos;
      }
    }
    table_[hole].slot = none;
    const auto parent = nodes_[slot].parent;
    if (parent == none) root_ = none;
    else {
      const auto sibling = nodes_[parent].child[nodes_[parent].child[0] == slot];
      const auto grand = nodes_[parent].parent;
      replace(grand,parent,sibling); nodes_[sibling].parent = grand;
      spare_.push_back(parent); refresh(grand);
    }
    set_free(slot,true);
  }
 private:
  struct Node {
    Index parent = none, child[2] = {none,none};
    int bit = 96;
    lp_id_t uniform = kNoLp; // mixed subtree, or the common partner of all its leaves
    std::uint64_t time = 0, uid = 0;
  };
  struct Entry { std::uint64_t uid = 0; Index slot = none; };
  int key_bit(Index slot, int bit) const {
    return bit < 64 ? (nodes_[slot].time >> (63-bit))&1 : (slot >> (95-bit))&1;
  }
  void replace(Index parent, Index from, Index to) {
    if (parent == none) root_ = to;
    else nodes_[parent].child[nodes_[parent].child[1] == from] = to;
  }
  void refresh(Index n, bool structural = false) {
    while (n != none) {
      const auto a = nodes_[nodes_[n].child[0]].uniform;
      const auto b = nodes_[nodes_[n].child[1]].uniform;
      const auto combined = a == b ? a : kNoLp;
      if (!structural && nodes_[n].uniform == combined) break;
      nodes_[n].uniform = combined;
      structural = false;
      n = nodes_[n].parent;
    }
  }
  void set_free(Index slot, bool available) {
    std::size_t bit = slot;
    for (auto& level : free_) {
      auto& word = level[bit/64];
      if (available) word |= 1ull<<(bit%64); else word &= ~(1ull<<(bit%64));
      available = word != 0; bit /= 64;
    }
  }
  std::size_t hash(std::uint64_t x) const {
    x ^= x>>30; x *= 0xbf58476d1ce4e5b9ull;
    x ^= x>>27; x *= 0x94d049bb133111ebull; x ^= x>>31;
    return x & (table_.size()-1);
  }
  Index capacity_, root_ = none;
  std::vector<Node> nodes_;
  std::vector<Index> spare_;
  std::vector<std::vector<std::uint64_t>> free_;
  std::vector<Entry> table_;
};
} // namespace nosig
