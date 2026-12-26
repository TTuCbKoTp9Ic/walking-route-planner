#!/bin/sh
cd "$(dirname "$0")"
[ -d "$HOME/.walking_planner/venv" ] || python3 -m venv "$HOME/.walking_planner/venv"
"$HOME/.walking_planner/venv/bin/pip" install -q -r requirements.txt && "$HOME/.walking_planner/venv/bin/python" run.py
