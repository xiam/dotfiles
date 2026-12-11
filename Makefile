SHELL := /bin/sh
PYTHON ?= python3
DOTFILES_HOME ?= $(HOME)

.PHONY: all install refresh-seeded plugins doctor render terminfo secrets-encrypt secrets-decrypt secrets-install test

all: install

install:
	$(PYTHON) scripts/install.py --home "$(DOTFILES_HOME)"

refresh-seeded:
	$(PYTHON) scripts/install.py --home "$(DOTFILES_HOME)" --refresh-seeded

plugins:
	$(PYTHON) scripts/plugins.py --home "$(DOTFILES_HOME)"

doctor:
	$(PYTHON) scripts/doctor.py --home "$(DOTFILES_HOME)"

render:
	$(PYTHON) scripts/render.py

terminfo:
	tic -x -o "$(DOTFILES_HOME)/.terminfo" third-party/xterm-ghostty.terminfo

secrets-encrypt:
	$(PYTHON) scripts/secrets.py encrypt

secrets-decrypt:
	$(PYTHON) scripts/secrets.py decrypt

secrets-install:
	$(PYTHON) scripts/secrets.py install

test:
	$(PYTHON) -m unittest discover -s tests -v
