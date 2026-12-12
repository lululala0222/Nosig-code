"""Faster, equivalent earliest-free-bin booking for the native optical channel.

Only the occupied-bin lookup changes. Native heap insertion, photon transmission,
time-bin conversion, RNG, channel loss and quantum operations are retained.
"""
from bisect import bisect_left, bisect_right
import heapq


class OccupiedIntervals:
    def __init__(self):
        self.starts = []
        self.ends = []  # inclusive; adjacent occupied intervals are merged

    def reserve(self, earliest):
        i = bisect_right(self.starts, earliest)-1
        if i >= 0 and earliest <= self.ends[i]:
            earliest = self.ends[i]+1
        i = bisect_left(self.starts, earliest)
        left = i > 0 and self.ends[i-1]+1 == earliest
        right = i < len(self.starts) and earliest+1 == self.starts[i]
        if left:
            self.ends[i-1] = self.ends[i] if right else earliest
            if right:
                del self.starts[i]
                del self.ends[i]
        elif right:
            self.starts[i] = earliest
        else:
            self.starts.insert(i, earliest)
            self.ends.insert(i, earliest)
        return earliest

    def consume_through(self, latest):
        i = bisect_right(self.ends, latest)
        del self.starts[:i]
        del self.ends[:i]
        if self.starts and self.starts[0] <= latest:
            self.starts[0] = latest+1


def install_interval_calendar(channel):
    if channel.send_bins:
        raise RuntimeError("install the channel calendar before any reservations")
    occupied = OccupiedIntervals()
    native_transmit = channel.transmit

    def schedule_transmit(min_time):
        min_time = max(min_time, channel.timeline.now())
        time_bin = channel.time_to_timebin(min_time, channel.frequency)
        time_bin = occupied.reserve(time_bin)
        heapq.heappush(channel.send_bins, time_bin)
        return channel.timebin_to_time(time_bin, channel.frequency)

    def transmit(qubit, source):
        result = native_transmit(qubit, source)
        # The native transmit method pops all older heap entries and the current
        # transmission bin. It requires an exact time-bin match when nonempty.
        occupied.consume_through(channel.time_to_timebin(channel.timeline.now(), channel.frequency))
        return result

    channel.schedule_transmit = schedule_transmit
    channel.transmit = transmit
