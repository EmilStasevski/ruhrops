# RuhrOps infrastructure. Bootstrap (infra/bootstrap) is applied once by hand.
#
#   make up        persistent + databricks (UC) + disposable (AKS)   ~10 min
#   make down      destroy disposable (run every evening)
#   make nuke      destroy disposable and persistent (keeps bootstrap/state)
#   make creds     kubeconfig for AKS via Entra ID (needs kubelogin)
#   make gitops    install Argo CD and hand the cluster to deploy/argocd
#   make image     build the API image (with the data snapshot) and push to ACR

SHELL := /bin/bash
export ARM_SUBSCRIPTION_ID ?= $(shell az account show --query id -o tsv)
TF := terraform
BACKEND := -backend-config=../backend.hcl
AUTO := -auto-approve -input=false

.PHONY: up down nuke creds gitops image plan init fmt check
API_VERSION ?= 0.2.0

init:
	cd infra/persistent && $(TF) init $(BACKEND) -input=false >/dev/null
	cd infra/databricks && $(TF) init $(BACKEND) -input=false >/dev/null
	cd infra/disposable && $(TF) init $(BACKEND) -input=false >/dev/null

up: init
	cd infra/persistent && $(TF) apply $(AUTO)
	cd infra/databricks && $(TF) apply $(AUTO)
	cd infra/disposable && $(TF) apply $(AUTO)
	@$(MAKE) --no-print-directory creds

gitops:
	scripts/bootstrap-gitops.sh

image:
	$(eval ACR := $(shell cd infra/persistent && $(TF) output -raw acr_login_server))
	az acr login -n $(firstword $(subst ., ,$(ACR))) >/dev/null
	docker build -f serving/api/Dockerfile -t $(ACR)/ruhrops-api:$(API_VERSION) .
	docker push $(ACR)/ruhrops-api:$(API_VERSION)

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
