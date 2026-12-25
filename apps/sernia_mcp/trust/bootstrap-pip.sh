#!/bin/sh
# PSF incident guidance: hash-pinned bootstrap, even when the starting pip is old.
# Pass the exact interpreter to repair. TLS verification remains enabled.
set -eu
"${1:-python3}" -m pip install --no-cache-dir --no-deps 'pip @ https://files.pythonhosted.org/packages/81/58/267b69da183283de67d6f1567dca30b7725f556a5a96451a096e426097e4/pip-26.3.1-py3-none-any.whl#sha256=5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb'
