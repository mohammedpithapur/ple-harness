#!/usr/bin/env bash
# Tests 1, 3 and 4 of the tuning plan, one after another (they share one free
# NVIDIA key, so they must not run at the same time):
#   run8    pipeline on Nemotron 3.5 Super   (does today's code work?)
#   strong  pipeline on Nemotron 3 Ultra     (second model for the Writeup)
#   single  reference loop on Super          (ablation: does the pipeline help?)
# Each: the same 9 tasks, 5 at a time, 8 s between one task's model calls,
# 3 h per task. Logs: ~/run8.log ~/strong.log ~/single.log; the run folder of
# each is named in its log. Start inside tmux:
#   tmux new-session -d -s plan 'bash ~/ple-harness/dev/test_plan.sh'
set -u
TASKS=data-hall-mep-routing,wind-diaphragm-shear,mv-conveyance-study,heat-rejection-life-cycle-cost,frame-extension-method,lv-cable-sizing,foundation-strategy,fire-test-validation-memo,emergency-spillway-check
H="$HOME/ple-harness"
export MIN_INTERVAL=8
bash "$H/dev/make_dev_entry.sh" "$HOME/ple-dev" "" pipeline 10800
bash "$H/dev/make_dev_entry.sh" "$HOME/ple-dev-strong" nvidia/nemotron-3-ultra-550b-a55b pipeline 10800
bash "$H/dev/make_dev_entry.sh" "$HOME/ple-dev-single" "" single 10800
cd "$HOME/ple" && source "$HOME/.local/bin/env"
for spec in "run8:$HOME/ple-dev" "strong:$HOME/ple-dev-strong" "single:$HOME/ple-dev-single"; do
  name=${spec%%:*}; entry=${spec#*:}
  # killed runs leave docker networks behind; the default pools hold ~30
  docker network prune -f >/dev/null 2>&1
  echo "$(date -u +%H:%M) starting $name" >> "$HOME/plan.log"
  uv run python eval/run.py "$entry" --env-file "$HOME/secrets/local.env" \
    --trials 5 --tasks "$TASKS" > "$HOME/$name.log" 2>&1
  echo "$(date -u +%H:%M) finished $name: $(grep -o '/home/[^ ]*/runs/[^ /]*' "$HOME/$name.log" | head -1)" >> "$HOME/plan.log"
done
echo "$(date -u +%H:%M) all done" >> "$HOME/plan.log"
