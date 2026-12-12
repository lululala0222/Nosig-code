PYTHON ?= python3
UV ?= uv
RESULTS ?= results
OUT ?= paper_figs
EXP ?= scripts/exp.py

.PHONY: camera-ready all-experiments e1 e2 e3 e4 e5 e6 e7 e8 e9 rebuttal psq-compare process-e1-traces process-e2-traces generate-configs exp-dry-run figures test-analysis paper-sync

generate-configs:
	$(PYTHON) scripts/run_target.py generate-configs --python "$(PYTHON)"

exp-dry-run:
	$(PYTHON) scripts/run_target.py exp-dry-run --python "$(PYTHON)" --exp "$(EXP)"

e1:
	$(PYTHON) scripts/run_target.py e1 --python "$(PYTHON)" --exp "$(EXP)"

e2:
	$(PYTHON) scripts/run_target.py e2 --python "$(PYTHON)" --exp "$(EXP)"

e3:
	$(PYTHON) scripts/run_target.py e3 --python "$(PYTHON)" --exp "$(EXP)"

e4:
	$(PYTHON) scripts/run_target.py e4 --python "$(PYTHON)" --exp "$(EXP)"

e5:
	$(PYTHON) scripts/run_target.py e5 --python "$(PYTHON)" --exp "$(EXP)"

e6:
	$(PYTHON) scripts/run_target.py e6 --python "$(PYTHON)" --exp "$(EXP)"

e7:
	$(PYTHON) scripts/run_target.py e7 --python "$(PYTHON)" --exp "$(EXP)"

e8:
	$(PYTHON) scripts/run_target.py e8 --python "$(PYTHON)" --exp "$(EXP)"

e9:
	$(PYTHON) scripts/run_target.py e9 --python "$(PYTHON)" --exp "$(EXP)"

rebuttal:
	$(UV) run python analysis/rebuttal.py --results "$(RESULTS)" --out "$(OUT)/rebuttal"

PSQ_INPUT ?= $(RESULTS)/raw/e17
PSQ_ARGS ?=
psq-compare:
	$(PYTHON) scripts/run_target.py psq-compare --python "$(PYTHON)" --results "$(PSQ_INPUT)" --out "$(OUT)" $(PSQ_ARGS)

process-e1-traces:
	$(PYTHON) $(EXP) --process-existing-traces --experiment E1

process-e2-traces:
	$(PYTHON) $(EXP) --process-existing-traces --experiment E2

all-experiments:
	$(PYTHON) scripts/run_target.py all-experiments --python "$(PYTHON)" --exp "$(EXP)"

figures:
	$(PYTHON) scripts/run_target.py figures --uv "$(UV)" --results "$(RESULTS)" --out "$(OUT)" $(if $(filter 1,$(SUPERSEDED)),--superseded-dry-run,) $(if $(filter 1,$(ALLOW_PARTIAL)),--allow-partial,)

test-analysis:
	$(PYTHON) scripts/run_target.py test-analysis --uv "$(UV)"

paper-sync:
	bash scripts/paper_sync.sh

rebuttal-sync: ## copy generated macro files into rebuttal/ (author rebuttal PDF)
	cp paper/numbers.tex rebuttal/numbers.tex
	cp paper_figs/rebuttal/numbers_rebuttal.tex rebuttal/numbers_rebuttal.tex
	cp paper_figs/rebuttal/numbers_psq.tex rebuttal/numbers_psq.tex
	grep -v 'PSQHorizonSeconds\|PSQIncludesContactUpdate' paper_figs/rebuttal/psq_memory/numbers_psq.tex > rebuttal/numbers_psq_memory.tex

CR_GEN ?= camera_ready/generated
CR_TMP ?= $(OUT)/camera_ready_tmp
camera-ready: ## regenerate every camera-ready number, table and figure from results/, then build both PDFs
	$(UV) run --with pandas python camera_ready/audit/regenerate_audited_results.py
	$(UV) run python analysis/psq_compare.py --input-dir $(RESULTS)/raw/e17 --host gpu4-direct --campaign e17-direct-gpu4 --out $(CR_TMP)/psq_direct
	$(UV) run python analysis/psq_compare.py --input-dir $(RESULTS)/raw/e17 --host gpu4-memory --campaign e17-memory-gpu4 --out $(CR_TMP)/psq_memory
	$(UV) run python analysis/rebuttal.py --results $(RESULTS) --out $(CR_TMP)/rebuttal
	cp $(CR_TMP)/psq_direct/numbers_psq.tex $(CR_GEN)/numbers_psq.tex
	grep -v 'PSQHorizonSeconds\|PSQIncludesContactUpdate' $(CR_TMP)/psq_memory/numbers_psq.tex > $(CR_GEN)/numbers_psq_memory.tex
	cp $(CR_TMP)/rebuttal/numbers_rebuttal.tex $(CR_GEN)/numbers_rebuttal.tex
	$(UV) run python analysis/camera_ready.py --out $(CR_GEN)
	cd camera_ready && latexmk -pdf -interaction=nonstopmode main.tex && latexmk -pdf -interaction=nonstopmode supplementary.tex
