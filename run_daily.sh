#!/bin/sh
cd "$(dirname "$0")"
python3 agent.py followup
python3 agent.py send
python3 agent.py status
