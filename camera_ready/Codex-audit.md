> **v9 status (2026-12-01):** This file retains the historical request/checklist. The returned full audit and matched endpoint timing records are now in `audit/NOSIG_V3_AUDIT.md` and `audit/matched_raw/`. The prior missing 16-core matched memory endpoint is resolved. For the narrower current paper claims, full memory scaling and memory scheduler factorial are future work, not blockers.

# v7 follow-up after the supplied audit (2026-12-01)

The user-provided Codex summary reports 15 checks, correction of the historical Serial memory observation path, a passing check.sh, and commits 626b18b / af9decb. The three CSV exports have been reconciled in the v7 manuscript. **The historical memory speedup is not a valid matched-work comparison.** No claim of a fair 14.227x memory speedup remains. The full PASS/FAIL/UNCERTAIN report has not been supplied to the manuscript editor.

Please return only the remaining evidence and reruns:
- Supply docs/NOSIG_V3_AUDIT.md with the individual status, exact source/line, invariant/limitations and counterexample (if any), especially for the theorem-to-code mapping.
- Run matched memory Serial and parallel timings (prefer same post-fix build, fixed horizon/campaign/seed/host, 5 or more retained repetitions, identical --obs deferred and logged zero delivery-time reads for all measured runs, count agreement; distinguish timing from diagnostic validation). Include per-run absolute times, flags, build/commit, affinity, execution order and exact observation counts; no selective exclusion. If pinning differs, quantify its effect.
- Report memory store x scheduler factorial (or keep C2 evidence restricted to direct).
- Regenerate matched memory Serial ratios only once the workload policies match. Keep the separately measured parallel-only memory wall-time ratios and phase shares distinct from any Serial ratio.
- Compile the v7 source under the full ACM template, keeping body plus floats <=10 pages (excluding references).

The earlier detailed audit checklist follows for traceability; any stale requests about legacy-statistic switches have been superseded by the v7 timing regeneration above.

---

# NoSig v3 — Codex 查核與重生資料任務

請在完整 NoSig repository（含原始碼、實驗腳本、analysis、raw results）中執行。先查證再回覆可追溯證據，必要時修正程式、重跑受影響的實驗。請勿刪除慢 run 或用舊 macro 假裝新統計已完成。

## P0. 研究正確性：theorem → implementation

1. Event order／tie-break
   - Serial global queue 與各 LP queue 的比較鍵是什麼？是否採用相同的 LP-local tie-break（timestamp, source LP, source sequence number）？
   - 同 timestamp 的 local event 若在 handler 中新生成，logical key 是否可能小於剛執行的事件？若有，實際順序應如何形式化？請給可重現的反例或證明不可能。
   - Outbox drain 後相同 timestamp 的跨 LP arrivals 是否與 serial 一致？不同 schedule 不應改變 LP-local order。

2. Ownership 與 lookahead（O1–O2）
   - 列出所有 inter-LP event types（photon arrival、BSM success/result、其他 classical messages 等）、sender/receiver、delay 公式、時間量化及最小 delay。
   - 查核所有 delay ≥ L（含 nanosecond rounding 與例外路徑）；direct 約 1.83 ms、memory 約 0.98 ms 是否是有效下界？
   - Sender 何時失去操作權、receiver 何時取得？Transit 中的 qubit 是否可能被 cutoff、discard、diagnostic 或 BSM 路徑操作？

3. Logical identity、local information、randomness（O3）
   - Logical event/pair/qubit IDs 是否與 worker order、allocator address、manager request arrival order 無關？若 runtime pair ID 不穩定，如何建立 schedule-independent logical lineage？
   - 逐一查核 protocol branch 是否依賴 live joint-state read、remote memory state、未送達的結果或其他 LP 並發可變資料？統計讀取是否不影響 protocol 決策？
   - 列出 measurement、BSM、basis、detector noise、swap success 的 RNG stream 與 draw allocation。跨 schedule 是否改變每 LP draw consumption？固定 seed 哪些 counts 一致、哪些 outcomes 僅保留分布？

4. Linearizability、LP 排他與 BSM
   - parallel_engine 等是否保證每個 LP 在一個 window 獨占執行？stealing、claim、exchange 是否重疊？
   - Pair operation 的線性化區間中，local decoherence、conditional probability、RNG draw、projection/deferred record、state update 是否全在同一原子操作內？
   - BSM 是否鎖兩 inputs、使用一致 lock order、重新 validate forwarded handles、初始化 successor 後 publish links 再 unlock？是否可能有 partial state、ABA、use-after-free 或 deadlock？給出同步順序及 invariant。
   - Reclamation 時是否還有 delayed event 或 in-flight handles？slot generation、pair ID、barrier lifetime 各如何保護？若有反例，給最小重現。

5. Terminal fidelity 語義
   - Serial reference 與 parallel finalize 是否皆於第二 endpoint retirement 評估，且只納入至少一個 delivered endpoint 的 finalized pairs？horizon 未完成 pair 是否一致排除？
   - 以 code trace 說明 retained density matrix 的 lineage、BSM outcome、local channels、frame correction、discard、retirement time、deferred projection 是否充分且唯一決定該 metric。
   - 第一次 retirement 的 measurement record 與後續 noise/measurement 如何計算 conditional probabilities？BSM 何時 materialize projection？若 correcting endpoint discarded，frame 如何處理？
   - 明確區分 delivery-time vs terminal 的 population/read time；驗證 diagnostic 不改變 protocol。必要時補最小 regression test。

**回覆格式：** 每項標記 PASS / FAIL / UNCERTAIN，提供 file:line、實際 invariant、反例（若有）、測試指令與結果。若 theorem 假設不符合實作，提出最小修正（修 code 或調整模型並重新證明），勿以 stress tests 通過取代 proof。

## P0. Benchmarking：統一 estimator、重生圖表

6. 回溯 E3（strong scaling）、E6（factorial）、E7（intensity sensitivity）及相關 macros 的 raw logs。以匹配 workload / horizon / topology / seed / observation policy / host / build / cohort / core budget 核對全部 repetitions；若有缺失則報告。
   - 固定 workload speedup = **mean(T_serial) / mean(T_parallel)**；efficiency = speedup/P，P 為總 physical cores（含 manager）。
   - 列出所有 P、兩類 protocol 的新 speedup、絕對 mean times、五次個別 timing、observed min–max（固定 mean Serial numerator）。適當提供 uncertainty，同時說明抽樣單位、小樣本限制。不把 min–max 稱 CI。
   - 區分 scaling cohort（約 8.9×/14.2×）與 independent factorial cohort（約 9.16× direct）；修正一 worker、慢 run（C1584 memory 等）、所有 C144/C528/C1584 及 sensitivity 數值，不用四捨五入的表格時間重建精確 ratio。
   - 報告 timing variability、outlier 保留與 execution order／是否隨機化，固定 seed 測量範圍；保留 slow runs。
7. 重生 generated/fig_e3_e4_scale.pdf、generated/tab_e6_ablation.tex、generated/tab_timing.tex、numbers.tex 及相關 E7 資料，核對所有 prose、captions 和 macros。完成才將 sections/eval.tex 的 \nosigregeneratedspeedupsfalse 切換為 true；同步更新 headline。
8. E4 保持 **event-rate weak scaling**。確認每 P 實際 event count、mix、跨 worker load、per-window event/phase I(x)、效率公式及各次 wall time。如果改 estimator，建議 ratio of mean one-worker and P-worker times，同時重生圖文；原稿明確採 paired-ratio mean，未重算不得變更。不得稱為 topology scaling。

## P1. Profiling 與 baseline fairness

9. 核對 85.4% Central service wait、29.9% Order-free lock acquisition、44.3% static barrier wait 的 computation、median/mean、sampling once per 64、cap、manager CPU exclusion 與 cohort。提供 per-run absolute phase times（若可取得）及 worker 最大值/均值。核對 1.18%/1.15% profiler overhead 的測試條件、instrument scope。
10. E6 factorial：確認 4×5 combinations 的 core counts、thread pinning、有效 workload/counters；Global lock vs Order-free 都是 16 workers，Central 15+1，Sharded 12+4。
11. 說明 Central request granularity：local/remote operations 是否全部 routed to service、BSM 是否 one request、flush 是否 batching。此 baseline 與 Parallel SeQUeNCe local/global manager 的差異？有無可行的 batched 或 local/remote-aware manager 比較？先提出成本與設計，再決定是否新增實驗；外部 router ring 不是 head-to-head。
12. 若成本可接受，在 C1584 memory 補代表性 profiling / factorial，檢查兩個 design choices 的效應；若無法做，明確報告目前 direct-mode evidence 的限制。
13. 確認 co-location event-weighted proxy（4.09/4.17、24.8%）及 static pilot imbalance（1.44）。Proxy 不等於整段模擬的 speedup 上界；600 s / 10 MHz placement trace 與 scaling cohort 分開。

## P1. Reproducibility 與圖表重生

14. 提供 commit/build ID、command/config/seed、compiler flags、machine/affinity、tool versions、實驗資料 manifest。確認所有 figure/table 來源和 cohort。若資源有限先完成舊數據重算及 code invariants。
15. 統一圖例：Order-free（非 Pair lock）、Delivery-time / Terminal（非 Naive / Retire-and-defer）、Event-rate weak scaling (fixed topology)。縮短圖例、留白；保留 1–2–4–8–16 core ticks、1×/ideal references、uncertainty 及統計 definition。不要為美觀改動原數據或隱藏不利結果。

## Return checklist

請回傳 Markdown 審計報告（逐項 PASS/FAIL/UNCERTAIN）、重生的數字及表圖、必要的 code/analysis diff、執行命令與測試結果，並標記尚未完成的實驗。用完整 ACM LaTeX 環境編譯修訂稿，正文（含所有非 reference floats）必須在第 10 頁結束或更早，不修改版面 margins 或全域字級。
