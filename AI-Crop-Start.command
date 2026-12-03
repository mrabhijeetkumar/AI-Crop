#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_dir"
printf '\nAI Crop — %s\n\n' "$project_dir"
printf '1. Start existing website\n2. Check ML environment and selected checkpoint\n3. Open dataset review\n4. Run validation audit\n5. Train NEW EfficientNet comparison (up to 24 epochs)\n6. Check project health (build, models, datasets, local API)\n0. Exit\n\n'
read -r -p 'Choose 0–6: ' choice
case "$choice" in
  1)
    command -v npm >/dev/null 2>&1 || { echo 'Node.js/npm is required for the website.'; exit 1; }
    if [[ ! -d node_modules ]]; then
      echo 'Website packages are missing. Run npm ci in this project folder, then retry.'
      exit 1
    fi
    exec npm run dev
    ;;
  2|3|4|5)
    [[ -x .venv-disease/bin/python ]] || { echo 'Run the consolidation setup first; see AI-Crop-Start.md.'; exit 1; }
    case "$choice" in 2) action=check ;; 3) action=review ;; 4) action=audit ;; 5) action=benchmark ;; esac
    exec .venv-disease/bin/python -u ml/disease/project.py "$action"
    ;;
  0) exit 0 ;;
  6)
    [[ -x .venv-disease/bin/python ]] || { echo 'Run the consolidation setup first; see AI-Crop-Start.md.'; exit 1; }
    exec .venv-disease/bin/python -u ml/disease/workspace_health.py
    ;;
  *) echo 'Please choose 0, 1, 2, 3, 4, 5 or 6.'; exit 1 ;;
esac
