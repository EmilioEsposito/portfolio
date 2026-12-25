#!/bin/sh
# Runs in the folder of this repository, before a job of the factory installs packages or asks
# Logfire. The argument is the name of the job: resolve, task or investigate.
#
# It removes a compromised certificate authority and checks what the tools trust, like the other
# workflows here. docs/PYTHON_TRUST.md has the reasons.
set -eu

sudo apt-get update
sudo apt-get install -y ca-certificates
sudo sh apps/sernia_mcp/trust/distrust-emsign.sh
if [ "$1" = investigate ]; then exit; fi # It uses only what the system trusts.
if [ "$1" = resolve ]; then node scripts/check-node-trust.cjs; fi # The others have no Node.
sh apps/sernia_mcp/trust/bootstrap-pip.sh python
python apps/sernia_mcp/trust/check_python_trust.py --require-uv
