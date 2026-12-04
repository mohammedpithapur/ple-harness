# Submission checklist (run on the VM)

1. Final dev run, all 29 tasks, real time limits (no PLE_BUDGET_SEC):
   bash dev/make_dev_entry.sh ~/ple-dev
   cd ~/ple && uv run python eval/run.py ~/ple-dev --env-file ~/secrets/local.env --trials 5 > ~/final.log 2>&1
2. Import that run's artifacts into the real entry (submission.yaml keeps google-cloud/gpt-oss-120b):
   cd ~/ple && uv run python -m kit artifacts ~/ple-harness --from ~/ple/runs/<final run dir>
3. Smoke test with the local stand-in proxy (google-cloud names -> NVIDIA free endpoint):
   python3 ~/ple-harness/dev/proxy.py 4000 &
   printf 'MODEL_PROXY_URL=http://host.docker.internal:4000\nMODEL_PROXY_KEY=local\n' > ~/secrets/proxy.env
   cd ~/ple && uv run python -m kit check ~/ple-harness --env-file ~/secrets/proxy.env
   (if the smoke test cannot reach the proxy, use --no-smoke and say so in the Writeup)
4. Commit artifacts/ and push; kit check must end with "ready to submit".
5. Writeup: repo URL + the 40-character SHA from `git rev-parse HEAD`; state that dev artifacts were
   generated with Nemotron 3.5 Super on NVIDIA's free endpoint, rubric judged by the same model.
