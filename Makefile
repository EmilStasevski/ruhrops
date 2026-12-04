# RuhrOps infrastructure. Bootstrap (infra/bootstrap) is applied once by hand.
#
#   make up        persistent + databricks (UC) + disposable (AKS)   ~10 min
#   make down      destroy disposable (run every evening)
#   make nuke      destroy disposable and persistent (keeps bootstrap/state)
#   make creds     kubeconfig for AKS via Entra ID (needs kubelogin)

SHELL := /bin/bash
export ARM_SUBSCRIPTION_ID ?= $(shell az account show --query id -o tsv)
TF := terraform
BACKEND := -backend-config=../backend.hcl
AUTO := -auto-approve -input=false

.PHONY: up down nuke creds plan init fmt check

init:
	cd infra/persistent && $(TF) init $(BACKEND) -input=false >/dev/null
	cd infra/databricks && $(TF) init $(BACKEND) -input=false >/dev/null
	cd infra/disposable && $(TF) init $(BACKEND) -input=false >/dev/null

up: init
	cd infra/persistent && $(TF) apply $(AUTO)
	cd infra/databricks && $(TF) apply $(AUTO)
	cd infra/disposable && $(TF) apply $(AUTO)
	@$(MAKE) --no-print-directory creds

down: init
	cd infra/disposable && $(TF) destroy $(AUTO)

nuke: down
	cd infra/databricks && $(TF) destroy $(AUTO)
	cd infra/persistent && $(TF) destroy $(AUTO)

creds:
	@cd infra/disposable && eval "$$($(TF) output -raw get_credentials)"

plan: init
	cd infra/persistent && $(TF) plan -input=false
	cd infra/databricks && $(TF) plan -input=false
	cd infra/disposable && $(TF) plan -input=false

fmt:
	$(TF) fmt -recursive infra

check:
	$(TF) fmt -check -recursive infra
	cd infra/persistent && $(TF) validate
	cd infra/databricks && $(TF) validate
	cd infra/disposable && $(TF) validate
