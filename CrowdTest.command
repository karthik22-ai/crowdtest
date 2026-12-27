#!/bin/zsh
# Double-click to start CrowdTest and open it in the browser. Close this window to stop it.
cd "${0:A:h}" || exit 1
if curl -s -o /dev/null http://localhost:8770/api/running; then open http://localhost:8770; exit; fi
python=.venv/bin/python
[[ -x $python ]] || python=../.venv/bin/python
[[ -x $python ]] || { echo "Set CrowdTest up first: see Run in README.md."; exit 1; }
(sleep 3; open http://localhost:8770) &
exec $python -m uvicorn app:app --port 8770
