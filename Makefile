.PHONY: run test check

run:
	AIJIA_WEB_PASSWORD="$${AIJIA_WEB_PASSWORD:-dev-password}" python3 server.py

test:
	python3 -m unittest discover -s tests -v

check:
	python3 -m py_compile server.py aijia/*.py tests/*.py
	node --check static/app.js
