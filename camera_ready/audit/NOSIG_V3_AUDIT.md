# NoSig v3 實驗與實作審計

審查基線為 `c5a330d`，實驗採 [campaign manifest](../analysis/campaign.json) 指定的原始 cohorts。下列狀態評的是現有證據能否支持各項要求。修正後的測試和歷史效能量測分開記錄。

## P0. 研究正確性

### 1. PASS — LP-local event order

- Serial global radix queue 先按 timestamp 分桶，同一 timestamp 交給 `EventHeap`。平行 direct 用 heap，memory 用 LP radix queue 並以相同 heap 處理同刻事件。三者同刻都按 `(src, seq)` 比較。`Lp::send` 以 sender 的 LP ID 與遞增序號指定 key。[event.hpp:34](../src/engine/event.hpp#L34) · [heap.hpp:29](../src/engine/heap.hpp#L29) · [radix_queue.hpp:17](../src/engine/radix_queue.hpp#L17) · [lp_radix_queue.hpp:18](../src/engine/lp_radix_queue.hpp#L18) · [lp.hpp:35](../src/engine/lp.hpp#L35)
- 已支援的 handler 中不可能生成 `t_new == t_current` 的 self event。初始 ContactStep 在執行前灌入；後續 ContactStep 增加至少 1 ns，Emit 強制至少 1 ns，Cutoff 的配置下限是 1 ns。LP 內新事件因此有嚴格較大的時間鍵。若未來新增零延遲 self event，當正在處理 `(t, src=7, seq=3)` 的 LP 2 插入 `(t, src=2, seq=8)` 時，完整 key 會回退。此時應把語義定義成從「目前已加入的事件」依 key 取最小值，或維持現行嚴格正延遲契約。[satellite_lp.cpp:7](../src/model/satellite_lp.cpp#L7) · [station_lp.cpp:68](../src/model/station_lp.cpp#L68) · [config.cpp:286](../src/core/config.cpp#L286) · [config.cpp:313](../src/core/config.cpp#L313)
- 令每個 window 為 `[W, min(W+L,horizon))`，其中 W 是待處理事件的全域最小時間。當輪新跨 LP 訊息最早在右邊界；A 後 drain，B 後才進下一輪。歸納可得每個 LP 在取出時間 t 時看見同一批可達到 t 的訊息，同刻依 key 排序，outbox 插入順序及 worker 指派都不影響取出次序。既有 probe 故意反序灌入同刻事件，並測先 peek 未來事件後才 drain 更早到達的情況。[parallel_engine.cpp:62](../src/engine/parallel_engine.cpp#L62) · [parallel_engine.cpp:150](../src/engine/parallel_engine.cpp#L150) · [test_parallel.cpp:70](../tests/test_parallel.cpp#L70) · [test_parallel.cpp:148](../tests/test_parallel.cpp#L148)

### 2. PASS — O1–O2，受審計的模型及配置

| 跨 LP 事件 | 方向 | delay | 標準場景下界 |
|---|---|---|---:|
| PhotonArrival | satellite → 指派的 ground station，各一個 half | slant range / c，取最近整數 ns | 1,834,602 ns |
| SwapResult，含成功、失敗、BSM label、correct bit | hub → 兩個各自的 leaf | great-circle distance × fiber index / c，取最近整數 ns | 980,678 ns |

- 事件型別全集只有這兩種跨 LP 路徑。失敗的 BSM 仍走相同光纖公式。圓軌道的斜距由反三角不等式下界為 altitude，固定 ECEF 也用相同半徑。選站時強制最小站距。正數的最近整數捨入不小於其理論下界向下取整，因此 `floor(h/c)`（direct）或 `floor(min(h/c,d_min*n/c))`（memory），單位 ns。標準配置為 550 km、200 km、1.47。上述整數也與歷史 JSONL 相符。同時發出的兩 half，其斜距差不超過兩站直線距離；光纖採較長的地表距離及折射倍率，因此 SwapResult 在幾何上晚於同一 pair 的 leaf photon。`Lp::send` 和 outbox 各有 Debug assert；lookahead 依幾何保證，Release 不依賴 assert。[event.hpp:15](../src/engine/event.hpp#L15) · [geometry.cpp:23](../src/model/geometry.cpp#L23) · [geometry.cpp:96](../src/model/geometry.cpp#L96) · [contact_plan.cpp:82](../src/model/contact_plan.cpp#L82) · [contact_plan.cpp:222](../src/model/contact_plan.cpp#L222) · [types.hpp:22](../src/core/types.hpp#L22) · [O2 probe](../tests/test_serial_sim.cpp#L80)
- Satellite 建立兩 half 並排入 PhotonArrival 後不保留可操作 handle。Transit 中仍指定 satellite 為 owner，直到目的 LP 在 arrival 的 atomic apply 設定 `owner`。飛行中的 half 尚無地面 slot。到達時可因無空位立即丟棄自己的 half；cutoff 與 BSM 只操作本地 slot。Delivery-time oracle 最早出現在 local SwapResult，並只在副本對尚活躍且已在 memory 的另一端補噪。BSM 可以沿另一端正在飛行的 pair 建立 forwarding，這是對 hub 自有 qubit 施加 instrument 的共同狀態表示，未把另一端的操作權交給 hub。[satellite_lp.cpp:54](../src/model/satellite_lp.cpp#L54) · [station_lp.cpp:46](../src/model/station_lp.cpp#L46) · [pair_state.hpp:177](../src/store/pair_state.hpp#L177) · [pair_state.hpp:190](../src/store/pair_state.hpp#L190)

### 3. PASS — O3，identity、protocol branches 與 draw allocation

- Event ID 可用 `(src,seq)`，pair UID 以 LP ID 與本 LP 的成功建立計數編碼，最高位區隔 swap successor。初始 qubit 是 `(emission UID, side)`；swap 保留兩個 outer endpoint，歷史 qubit 經由 `forward_qubit` 對應 successor 的 0/1。分析可重建 `(hub LP, local successful-swap index, input UIDs, measured sides)`，不需以指標、worker 或 manager arrival 當邏輯 ID。ID 計數器的 40-bit 容量是實作邊界。[lp.hpp:35](../src/engine/lp.hpp#L35) · [satellite_lp.cpp:54](../src/model/satellite_lp.cpp#L54) · [station_lp.cpp:14](../src/model/station_lp.cpp#L14) · [pair_state.hpp:246](../src/store/pair_state.hpp#L246)
- Satellite 的條件來自接觸表、local generation 與 emission clock。Station 的 admission、cutoff、swap partner、stale result 來自本地 slot、generation、UID、已收訊息。Swap Bernoulli 決定成敗，BSM label 只進訊息與 receiver 的 Pauli correction。量測 outcome 和診斷量只進紀錄、統計，live joint-state read 用於實現條件機率，沒有 protocol branch 使用遠端未送達結果。[satellite_lp.cpp:19](../src/model/satellite_lp.cpp#L19) · [station_lp.cpp:14](../src/model/station_lp.cpp#L14) · [memory_index.hpp](../src/model/memory_index.hpp) · [pair_state.hpp:153](../src/store/pair_state.hpp#L153)
- 每個 LP 以 `(seed, LP id)` 建 xoshiro stream。Satellite shuffle 每次交換一 draw，emission clock 每次一 draw，含 zero rate。Station consuming measurement 順序為 basis 1、Born uniform 1、detector flip 1。每次實際 swap attempt Bernoulli 1；只有成功再取 BSM uniform 1。條件依據是同一 LP 的既定事件及 draw，與 joint state 數值無關。Instrumentation 用獨立 sampler。固定 seed 下事件按型別、pairs、delivery、discard、swap 次數、basis sift counts 應相同；BSM label、測量 bit、sifted errors、QBER 及 terminal fidelity 在理論上保證聯合分布，實作浮點比較另有誤差。Delivery-time oracle 會因觀測時機受排程影響。[lp.hpp:22](../src/engine/lp.hpp#L22) · [rng.hpp](../src/core/rng.hpp) · [satellite_lp.cpp:13](../src/model/satellite_lp.cpp#L13) · [station_lp.cpp:7](../src/model/station_lp.cpp#L7) · [instrument.hpp:18](../src/core/instrument.hpp#L18) · [draw-delta probe](../tests/test_serial_sim.cpp#L80)

### 4. PASS — LP 排他、線性化與回收

- Static placement 是分割；dynamic-claim 的單 cursor 與 sticky 的各 owner-list cursor 以 atomic fetch-add 分配不相交範圍。每輪每 LP 有唯一 claim，steal 用同一 owner-list cursor。A 封住 queue execution 後才 drain，路由使用本輪 owner 或 `lp % T`，B 的最後抵達者才做重排和 cursor reset。不同 phase 的同一 LP queue 寫入無重疊。[scheduler.cpp:140](../src/engine/scheduler.cpp#L140) · [parallel_engine.cpp:94](../src/engine/parallel_engine.cpp#L94) · [parallel_engine.cpp:150](../src/engine/parallel_engine.cpp#L150)
- Order-free apply 先鎖 live pair 並在鎖下驗證 forwarding；catch-up、conditional probability、以預抽 uniform 選擇 outcome、retirement record 與 state update 全在該 critical section。LP RNG **抽數在 store 呼叫前**，同一 LP 的排他性保證下一 draw 無法插入，uniform 也不依賴 pair 狀態，故可等價看成將事先綁定的 randomness 帶入 instrument。[station_lp.cpp:7](../src/model/station_lp.cpp#L7) · [orderfree_store.cpp:109](../src/store/orderfree_store.cpp#L109) · [orderfree_store.cpp:137](../src/store/orderfree_store.cpp#L137) · [pair_state.hpp:188](../src/store/pair_state.hpp#L188)
- BSM resolve → 依 `std::less` 為指標排序 → 雙鎖 → revalidate → 初始化 successor 及 ancestry → publish forwarding → 解鎖。單 pair 路徑離開舊鎖才追下一把；雙鎖順序一致，已 forward 的重試不帶鎖。兩個 publish 分開執行，第一個 publish 即可讓持有第一條鏈的 lock-free reader 找到已完整初始化的 successor，第二條鏈仍無法在 parent 上完成操作，因 parent lock 尚未釋放。後繼操作若取得 successor lock，看到的是完整狀態。[orderfree_store.cpp:153](../src/store/orderfree_store.cpp#L153) · [pair_state.hpp:246](../src/store/pair_state.hpp#L246)
- 仍在飛行的 PhotonArrival 引用未 retired 的 endpoint，因此包括其祖先的物件樹不可回收。Station slot 退休後移出 memory index。延遲 Cutoff 只持 slot index+generation，SwapResult 只持原始 UID，不帶 pair 指標；命中有效 slot 才能取得 handle。兩端退休的 root 才列入 finalized，A 後所有 LP 已退出 store 操作，無 in-flight dereference，回收整棵 tree。Serial 立即回收，呼叫端只清本站 slot/索引。Manager flush 在 A 後並等待 acknowledged；Sharded 跨 shard merge 用排序 manager gates、先 reserve 兩 root、轉移後 merge。這個生命期證明限於現有模型事件，每個延遲 pointer-bearing 新事件都需要同樣的生命期約束。[station_lp.cpp:68](../src/model/station_lp.cpp#L68) · [orderfree_store.cpp:191](../src/store/orderfree_store.cpp#L191) · [serial_store.cpp:12](../src/store/serial_store.cpp#L12) · [manager_store.cpp:184](../src/store/manager_store.cpp#L184)

### 5. PASS — Terminal fidelity 語義與 oracle 隔離

- 第二 endpoint retirement 令 root finalized；Serial 當場 observe，平行在 A 後讀取同一不可再變動的狀態。兩者都以 `delivered[0] || delivered[1]` 納入，未 finalized 的 horizon pair 排除；BSM 已退休兩端的 successor 直接進 finalized 路徑。Delivery-time 則在第一個執行到的 delivery 讀副本（平行下可能和 timestamp 最小的 delivery 不同），可納入 horizon 尚活的 pair，補上對端至當前時刻的噪聲及 pending frame。[pair_state.hpp:207](../src/store/pair_state.hpp#L207) · [pair_state.hpp:259](../src/store/pair_state.hpp#L259) · [pair_state.hpp:282](../src/store/pair_state.hpp#L282) · [serial_store.cpp:36](../src/store/serial_store.cpp#L36) · [orderfree_store.cpp:191](../src/store/orderfree_store.cpp#L191)
- Retained matrix 由輸入 pair、hub 本地噪聲、BSM label 與 outer endpoint 到 retirement 各自的 local channels、frame correction、discard 決定。第一次 consuming measurement 記 raw sampled bit、basis、flip 後 bit，保留未投影的矩陣。後來另一端先 catch-up 並視訊息做 correction，再依第一個 raw bit 在副本投影後算 conditional probability。兩端的子系統 maps 可交換；若遇到後續 BSM，才把尚未 materialize 的投影寫回輸入狀態。在現行單次 swap 的 delivered lineage，outer consuming measurement 在 SwapResult 後，故不會出現後續 BSM。若 correcting endpoint 已 discard，其狀態是 `I/2` 張量另一端的 marginal，pending Pauli 無效。[pair_state.hpp:143](../src/store/pair_state.hpp#L143) · [pair_state.hpp:190](../src/store/pair_state.hpp#L190) · [pair_state.hpp:246](../src/store/pair_state.hpp#L246) · [test_pair_ops.cpp:100](../tests/test_pair_ops.cpp#L100)
- 改正 Serial 的觀測開關後，`micro_race` regression 比較同 seed、同 horizon 的兩種政策，要求 terminal mean 與全部 protocol counts 相等，同時要求只在 naive 模式有 delivery-time reads。既有兩種政策下的跨 engine 比較都保留完整 assertion。[run.cpp:18](../src/engine/run.cpp#L18) · [test_serial_sim.cpp:239](../tests/test_serial_sim.cpp#L239) · [test_parallel.cpp:86](../tests/test_parallel.cpp#L86)

## P0. Benchmarking

### 6. FAIL — 歷史 memory baseline 的實際觀測策略不同

**反例。** 歷史 `3d9dd3e:src/engine/run.cpp` 的 Serial 路徑硬編碼 `StoreParams{T2,true}`，parallel 路徑才用 CLI。E3 `L_memory` 五筆 Serial 的 `obs` 都是 `deferred`，每筆實際多做 **26,077,267** 次 delivery-time oracle；C528 memory 為 **20,702,273**，C144 memory 為 **144,963**。平行 deferred 沒做這些讀取。Direct 沒有 delivery，Serial 該計數為 0。現行兩個 engine 都依 CLI 設定執行。舊 memory 速度比可以重算及重現，分母與分子的觀測工作量仍不同。論文已在摘要和實驗設定明說這個限制。[固定 workload 逐跑資料](../paper_figs/timing_cohorts.csv) · [E3 原始 JSONL](../results/raw/e3/gpu4.jsonl) · [run.cpp:18](../src/engine/run.cpp#L18)

E3 630、E5 210、E7 140 筆均符合預定五次 repetitions，共 15 個 workload/cohort 群組。同組 config hash、horizon、release build、host、seed、event count、lookahead、protocol counters 相符，診斷欄位差異如上。所有平行 runs 的 worker 與 manager affinity count 相符且 CPU ID 不重疊。Serial 單執行緒，歷史紀錄 `pinned=false`，未固定 CPU ID。E3 與 E6 的 Serial 基線獨立，C1584 direct 兩組都處理 345,476,033 個事件。最終 campaign 以來源 host 和 build 選擇，不包含 superseded runs。[manifest](../analysis/campaign.json) · [規格](../experiments.yaml) · [完整性報告](../paper_figs/REPORT.md)

按原始秒數計算 `S = mean(T_serial) / mean(T_parallel)`、效率 `S/P`，P 包含 manager。範圍固定分子，以 `B/t_i` 取 min–max。每個 store、scheduler、P、protocol 的五次秒數、平均、sample SD、效率與 observed min–max 都在 [點位表](../paper_figs/audit_timing_points.csv)。抽樣單位是一個在固定 seed 上執行的 process；SD 與範圍描述感測到的 timing variability。每點只有五次且依 config → variant → core budget → seed → rep 的固定順序展開、無隨機化，沒有宣稱信賴區間或跨 seed、跨主機的時間變異。JSONL 逐列 timestamp 可檢查實際順序與續跑。[exp.py:338](../scripts/exp.py#L338) · [exp.py:1495](../scripts/exp.py#L1495)

| E3 Order-free | 16 核 direct | 16 核 memory，歷史基線 |
|---|---:|---:|
| C144 | 2.28781× | 2.38872× |
| C528 | 7.18333× | 13.15617× |
| C1584 | 8.87970× | 14.22702× |

C1584 direct E3 的 Serial/Order-free 平均為 40.214652 / 4.528832 s，E6 則為 40.578617 / 4.428150 s、9.16378×。C1584 memory E3 的 Serial/Order-free 16 核平均為 164.167313 / 11.539125 s。一 worker 五次是 157.420331、157.246422、157.417819、157.288155、267.542511 s，全部保留；平均 179.383048 s，速度比 0.91518×，observed [0.61361, 1.04401]。先前對逐跑比值取平均約 0.957×。C528 一 worker direct/memory 分別為 0.85687× / 1.00783×。E7 跨過 50% 效率的首個點是 3 GHz、約 32,196 events/nominal window、8.39509×（52.47%）；七組 16 核 speedup 隨強度為 0.52257、1.34953、3.03113、4.71119、7.23431、8.39509、10.27463×。[計時點位表](../paper_figs/audit_timing_points.csv) · [高變異點](../paper_figs/REPORT.md#timing-dispersion)

### 7. PASS — 歷史資料已依新 estimator 重生

重生 [scaling PDF](../paper/generated/fig_e3_e4_scale.pdf)、[E6 表](../paper/generated/tab_e6_ablation.tex)、[絕對時間表](../paper/generated/tab_timing.tex)、[macros](../paper/numbers.tex) 及上列 E7 點位資料。1 位小數四捨五入後，C1584 仍顯示 8.9× / 14.2×，E6 仍顯示 9.16×。實際 checkout 沒有 `\nosigregeneratedspeedupsfalse` 巨集或對應條件；正文直接使用重生的 macros，已更新 estimator、範圍與 memory 限制。[eval.tex:51](../paper/sections/eval.tex#L51) · [write_numbers.py:202](../analysis/write_numbers.py#L202) · [fig_e3_e4_scale.py:205](../analysis/fig_e3_e4_scale.py#L205)

### 8. PASS — E4 固定拓樸的 event-rate weak scaling

固定 C528、60 s、seed 1。強度 `10^9 * P/16` Hz，保留五個以 rep 配對的 `t(W1,1)/t(WP,P)` 的算術平均。以下事件數為每個點的實際總數，各 rep 相同。`audit_e4.csv` 有五次各自 wall time、事件 mix、events per window、兩類 worker imbalance、以及配對比值和範圍。I(x) 實作為每輪 worker 最大值的總和除以所有輪 worker 平均值的總和，分別對 events 及 phase-A 秒數計算。這是 ratio of sums。JSONL 還有每 100 輪抽存的 per-worker `window_samples`。60 s 的 ContactStep 固定 31,680 個，memory 多出 cutoff 與 SwapResult，不能用純線性 event mix 代表。這兩條 weak scaling 曲線各自使用 parallel W1，比較避開 Serial 的額外 oracle 差異。[E4 逐跑資料](../paper_figs/audit_e4.csv) · [parallel_engine.cpp:188](../src/engine/parallel_engine.cpp#L188) · [fig_e3_e4_scale.py:108](../analysis/fig_e3_e4_scale.py#L108)

| P | Direct events | Memory events | Direct efficiency | Memory efficiency |
|---:|---:|---:|---:|---:|
| 1 | 21,657,315 | 41,163,106 | 1.0000 | 1.0000 |
| 2 | 43,442,539 | 82,922,650 | 0.5185 | 0.7674 |
| 4 | 87,546,852 | 165,707,278 | 0.4553 | 0.7320 |
| 8 | 174,040,652 | 331,750,373 | 0.4290 | 0.6804 |
| 16 | 347,585,309 | 652,369,515 | 0.3870 | 0.5669 |

## P1. Profiling 與 baseline fairness

### 9. PASS — phase shares 與 overhead 可由原始秒數重現

85.4% Central sticky service、29.9% Order-free sticky lock 皆為 C1584 direct E5 各次 `sum(worker phase)/sum(all six worker phases)` 的五次中位數。44.3% 靜態 barrier 先取同 rep 的三個 static scheduler share 算術平均，再取五次中位數。圖中 stacked bars 採每個點五次 share 的平均。Manager CPU time 不進 worker 分母。圖和 macro 的統計量各自標明。[write_numbers.py:263](../analysis/write_numbers.py#L263) · [fig_e5_breakdown.py](../analysis/fig_e5_breakdown.py) · [eval.tex:127](../paper/sections/eval.tex#L127)

每個完整的 64 次 acquisition 或同步 request 區塊選一個 pseudo-random 位置量測，乘以 64，最後依 worker 將估計值 cap 在原本的 event time，再從 event 扣除。Central wait 包含提交至回覆的服務往返，flush 歸入 barrier observation phase。Order-free lock acquisition 包含 try-lock 和必要的 spin，現有資料無法拆成 cache-line 取得與真正等待。各 run 的 phase 累加、worker 平均與最大秒數在 [worker phase 資料](../paper_figs/audit_worker_phases.csv)。[instrument.hpp:18](../src/core/instrument.hpp#L18) · [parallel_engine.cpp:217](../src/engine/parallel_engine.cpp#L217) · [manager_store.cpp:42](../src/store/manager_store.cpp#L42)

1.18% direct 與 1.15% memory 可從開發機 `yiting` 的 `results/perf_instrument_{direct,memory}_{1,2,3}_{on,off}.jsonl` 取最後兩筆六 worker、C528、60 s 的 rows 重現。三個 blocks 共各六筆，direct on/off 平均 6.161921 / 6.090203 s，memory 26.113114 / 25.816854 s；公式是 `mean(on)/mean(off)-1`。這些是 `7da3fac4` dirty 開發 build，不是 gpu4 或 E5 overhead。開關 `NOSIG_NO_INSTR` 同時涵蓋 phase clocks、wait samples 與 per-window telemetry，不能把差額歸因給某一 sampler。[PERF_REPORT.md:289](PERF_REPORT.md#L289) · [CMakeLists.txt](../CMakeLists.txt) · [原始記錄範例](../results/perf_instrument_direct_1_on.jsonl)

### 10. PASS — E6 factorial 的四種 store × 五種 scheduler

C1584 direct 15 s，20 個 parallel cells 各五筆；另外五筆 Serial。兩 lock stores 16+0，Central 15+1，Sharded 12+4。每列有效 seed、config、event totals 和完整 protocol count 都相符，parallel affinity 的 worker/manager IDs 各自佔不同 physical core 的 representative CPU。setup、pilot 與 placement preprocessing 不計入 `wall_s`。Factorial 取自 E5 C1584 該 cohort；C528 direct 的另一組 E5 phase evidence 有獨立 config。[affinity.cpp](../src/engine/affinity.cpp) · [run.cpp:28](../src/engine/run.cpp#L28) · [E6 生成表](../paper/generated/tab_e6_ablation.tex) · [逐跑資料](../paper_figs/timing_cohorts.csv)

### 11. PASS — Central 粒度和可行替代 baseline 的邊界

Central 把 create、apply 和 BSM 全部送往同一 manager，worker 同步等待。BSM 一次 Merge；forwarded apply 可收到 redirect 再送一個 Apply。每一輪每個 manager 一次 Flush，批次 observe/reclaim 已完成 roots，普通 requests 沒有跨事件合批。Sharded 在同 shard 上可一次 Merge，跨 shard 有 reserve、transfer、merge。Parallel SeQUeNCe 在各 MPI process 內以 local QSM 處理只包含本地 qubits 的狀態，跨 process entanglement 由 global QSM 服務；不需回覆的 requests 可先累積，遇需結果的 request 或同步時再送出。E0 router ring 只提供其自身的 process speedup。可做的下一個 same-kernel baseline 是按 station/worker 共享域區分 local fast path 與需 manager 的 pair，成本是處理 owner 轉移、sticky 重分配、forwarding/BSM 成對遷移與回收，並為管線重做 count/TSan gate。獨立 state operations 的 per-worker microbatch 較容易，但需保留同 LP 的依賴及同步回覆語義；不能直接合併由回覆觸發的未來 request。兩種版本都應用同一實體核預算和 workload。[manager_store.cpp:173](../src/store/manager_store.cpp#L173) · [manager_store.cpp:228](../src/store/manager_store.cpp#L228) · [related.tex](../paper/sections/related.tex) · [E0 ring driver](../scripts/sequence_ring_worker.py) · [Wu et al. 2024 §4.2.1](https://bpb-us-w2.wpmucdn.com/voices.uchicago.edu/dist/0/2327/files/2024/08/ParallelSimulationQuantumNetworks.pdf)

### 12. UNCERTAIN — C1584 memory 有 store profiling，完整 scheduler factorial 未量

已從 E3 切出 C1584 memory 同為 16 核、sticky scheduler 的五次 phase。Central service 中位 share 82.56%，Order-free lock acquisition 24.50%，Sharded wait 81.53%，Global lock 50.57%。這些都是並行端互相比，使用同一 deferred 策略。可作為 access-path 的代表性 profiling；目前缺同 workload 五種 scheduler 的 cells，因而保留 direct-mode factorial 的範圍。按舊資料，完整 E3 memory 重跑的純 simulator wall time 約 13.5 小時，尚未含 idle 等候和 setup；也沒有把它當成新 C1584 memory factorial 的實測成本。[phase 資料](../paper_figs/audit_worker_phases.csv) · [舊計時](../paper_figs/audit_timing_points.csv)

### 13. PASS — Co-location proxy 與 static pilot

從 E1 CSV 重算每個完整 L bin 的 `N_w/M_w` 依 `N_w` 加權，C528/C1584 memory 各有 61,182 個完整非空 bins，分別 4.085245× / 4.166541×，C528 的最大 component 事件總和占 24.80%。分子和分母分別跨窗求和才會得到等成本事件下另一種聚合上限。這些都是以事件數刻畫 co-location，沒有用來限制 wall-clock speedup。從 E2 的 6,000 個非空 bins 重算 16 worker 的 1.436904，資料是 C528-long direct、600 s / 10 MHz、100 ms bin 中含 idle worker 的 heaviest-to-mean 比值的中位數，placement 用全程 pilot LPT。E1/E2 trace cohort 與 E3 timing cohort 分開。[E1 C528](../results/analysis/E1_C528_memory_summary.json) · [E1 C1584](../results/analysis/E1_C1584_memory_summary.json) · [E2](../results/analysis/E2_M_long_summary.json) · [eval.tex:91](../paper/sections/eval.tex#L91)

## P1. 可重現性

### 14. PASS — cohort manifest、命令和來源

- Timing campaign 為 gpu4，Xeon w5-3435X，16 實體核／32 logical CPUs，GNU 13.3.0，Release，seed 1。E3/E5/E7 build `3d9dd3ed47c27525b0d46cdde14eed18b1c9fe7e`；E4 `e3ac7164c5a1a18d21937a7e111376d9cbd6379c`。flags `-O3 -DNDEBUG -Wall -Wextra -Wpedantic -ffp-contract=off -march=native -std=c++20`。run/config path、canonical hash、input SHA-256、timestamp、rep、CPU lists、diagnostic 計數保存在 [timing CSV](../paper_figs/timing_cohorts.csv)。原始 log 的逐行位置可回溯到 [results/raw](../results/raw)。[機器紀錄](../results/machine/gpu4.txt) · [campaign manifest](../analysis/campaign.json)
- 歷史 campaign 可用該 build 的 `python3 scripts/exp.py --experiment E3`（或 E4/E5/E7）重建點位，E4 configs 由 `python3 scripts/gen_configs.py` 產生。單一平行點例如 `./build/nosig --config configs/L_direct_15s.json --engine parallel --store orderfree --sched dynamic --threads 16 --seed 1 --obs deferred`。Serial 用一 thread 和 serial store，E6 的 model/seed-matched placement pilot 經 driver 準備。E9 由 E9 raw → fig_e9_bias/numbers；E8 由 E8 raw → tab_e8_correct；E0 由 SeQUeNCe raw → fig_e0_sequence；E1/E2 用 trace products → fig_e1_e2_why/workloads；E3/E4 用 fig_e3_e4_scale；E5 用 fig_e5_breakdown；E5/E6 用 tab_e6_ablation；E7 用 write_numbers/audit_timings。[exp.py:760](../scripts/exp.py#L760) · [build_all.py](../analysis/build_all.py) · [audit_timings.py](../analysis/audit_timings.py)
- 本次分析是 Python 3.14.4、uv 0.13.8、repo `uv.lock`；PDF 是 TeX Live 2025、repo acmart class。歷史 build 並未附 executable 的 content hash，dirty 開發 profiler build 也缺完整改動集，這兩項可重現性比正式 timing campaign 弱。

### 15. PASS — 圖例、刻度與 ACM 編譯

已更新 Order-free、Delivery-time、Terminal 與固定拓樸 weak scaling 標示。強 scaling 顯示 1/2/4/8/16 核 tick、1× 和 ideal reference，弱 scaling 保留 paired estimator 和 observed ranges。PDF 檢查確認向量圖、嵌入字型、最小 8 pt 與 ACM 欄寬。修訂稿沿用課程提供的 acmart class 與 conference header 設定（見 Q2、Q8 紀錄），啟用匿名與行號，維持 margins 和全域字級。編譯後 References 起於第 10 頁，正文及所有非 reference floats 在第 10 頁內。[修訂稿](../paper/main.pdf) · [圖表驗證腳本](../analysis/p8_report.py) · [模板決策](QUESTIONS.md#q2-結論2026-11-15課程模板已放在-docstemplate)

## 驗證與尚未量測的項目

```bash
make test-analysis
.venv/bin/python analysis/build_all.py
.venv/bin/python analysis/audit_timings.py
(cd paper && latexmk -g -pdf -interaction=nonstopmode -halt-on-error main.tex)
scripts/check.sh
```

- 完整 `scripts/check.sh` 通過。Release 與 TSan 的 CTest 各 3/3，Release 與 TSan count-invariance 都通過，統計等價 gate 通過，`make test-analysis` 13/13。另執行資料驗證與 ACM 全量重編。Sandbox 內使用 `UV_CACHE_DIR=/tmp/nosig-uv`、`MPLCONFIGDIR=/tmp/nosig-mpl` 與既有環境（`UV_NO_SYNC=1`）。
- 本機 `taskset -c 0 ./build/nosig --config configs/S_memory.json --engine serial --obs MODE --seed 1` 以 naive、deferred、deferred、naive 順序各跑兩次。這是同 binary 的診斷開關檢查，兩組均為 5,556,953 events，平均約 0.561 / 0.567 s，四次短跑的範圍不足以量化正式 overhead。成果只記入開發 perf log，未用來校正 gpu4 的歷史數字。[perf_log.csv](../results/perf_log.csv)
- 歷史 memory fair rerun 要在修正的同一 clean Release build 重新配對 Serial / parallel、pinning policy、workload/seed 和獨立 cohort。優先跑三個 memory workload 的 16 核 headline，再補完整曲線及 memory scheduler factorial。現行範圍保留舊資料與明示限制；新資料不得混接到舊 cohort。
- E9 的 Serial deferred raw 也額外計算 delivery-time 值，但 terminal mean 是相同的函數且診斷沒有 protocol side effects。E9 terminal 的 correctness observation 可以保留，E9 timing 若作效能用途則須匹配觀測政策。
- Batched／local-aware Central 比較未執行。本次未改原始結果或丟棄任何慢跑。

## 2026-12-01 v7 跟進

### 6、7. PASS — post-fix 配對計時與重生

新 cohort 涵蓋 C144、C528、C1584 memory，分別模擬 10、60、15 s。Serial 與 16-core Order-free／Sticky 使用同一 gpu4 Release build、seed 1 及 `--obs deferred`。每個 workload 每端各五次，30 筆全數保留。表中 speedup 採平均時間之比，範圍以固定 Serial 平均時間除以各次平行時間，sample SD 描述這五次固定-seed process timings 的變異。

- 每筆的 `extra.delivery_time_reads` 都是 0。此欄取自實際執行的診斷計數，在 wall timer 之後、移除 deferred diagnostic metrics 之前輸出。各 workload 的 event mix、完整 protocol counts 及 config hash 與歷史同設定平行端相符。Naive 正值與 terminal invariance 由獨立 regression 驗證。[run.cpp:19](../src/engine/run.cpp#L19) · [test_serial_sim.cpp:239](../tests/test_serial_sim.cpp#L239)
- `taskset` 將 Serial 固定在 worker 0 的實體核心，平行端固定在 16 顆不同實體核心。Serial 的 top-level `pinned=false` 只描述引擎內的 pin 開關，實際外部 affinity 與命令記在 `extra`。兩端在同一 core placement 規則下量測。
- 依 C144 → C1584 → C528 執行。reps 1/3/5 先 Serial，2/4 先 parallel，採預定交替順序。原始資料逐列記錄完整 command、執行序、起訖時間、CPU mask、build、flags、binary/config SHA-256、計時前外部 CPU 用量及全部 counts。首次啟動時 tmux 缺 CMake PATH，修正後開始計時，當時尚未產生樣本。[原始 JSONL](../results/raw/e3m_matched/gpu4.jsonl) · [機器與建置 manifest](../results/machine/gpu4-v7-matched.json) · [idle gate](../results/analysis/v7-matched-idle.jsonl)
- v7 的 matched table 和 macros 只用新 cohort。歷史 memory 圖仍顯示原平行端絕對時間，Central/Order-free wall-time 比值與 phase shares 仍由原平行 cohort 計算。[逐點計時 CSV](../paper_figs/v7-matched/matched_memory.csv) · [配對表](../paper_figs/v7-matched/tab_matched_memory.tex) · [新 macros](../paper_figs/v7-matched/numbers_matched_memory.tex)

| Memory workload | Serial mean (s) | Order-free mean (s) | Speedup | Efficiency | Observed min–max |
|---|---:|---:|---:|---:|---:|
| C144 | 0.660322 | 0.264616 | 2.495399× | 15.60% | 2.479980–2.514930 |
| C528 | 152.460011 | 11.107533 | 13.725821× | 85.79% | 13.702967–13.740375 |
| C1584 | 173.340289 | 11.476390 | 15.104078× | 94.40% | 15.095810–15.110175 |

### 12. UNCERTAIN — memory C2

C2 的 store × scheduler factorial 採 direct-mode 證據。新 memory cohort 固定 Sticky，補上 16-core Order-free 與 Serial 的比較。原 memory 平行 profiling 仍支持 C1 的 access-path 分析。

### 14、15. PASS — v7 原始碼與 ACM 編譯

使用上傳的 `NoSig-1201-v7-source.zip`。修訂版加入 matched table、開啟 review 行號，並以局部改寫處理過長行。使用完整 ACM 字型及 class，保留 margins 和全域字級。References 由第 9 頁開始，最後一個非 reference float 位於第 10 頁，PDF 共 10 頁。未見未定義引用或 overfull hbox。[修訂稿 PDF](../paper/v7/NoSig-1201-v7-matched.pdf) · [修訂稿源碼 ZIP](../paper/v7/NoSig-1201-v7-matched-source.zip)

```bash
NOSIG_BUILD_JOBS=4 scripts/build.sh release
python3 scripts/matched_memory.py CLEAN_CHECKOUT OUTPUT_DIR  # gpu4
python3 analysis/tab_matched_memory.py --out paper_figs/v7-matched
latexmk -pdf -interaction=nonstopmode -halt-on-error main.tex  # 修訂後 v7 source
scripts/check.sh
```

完整 `scripts/check.sh` 通過 Release、TSan、計數不變式及統計等價檢查。分析器另以小型測試資料驗證估計式，並確認會拒絕非零診斷次數。
