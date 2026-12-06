.DEFAULT_GOAL := up
COMPOSE ?= sudo docker compose
APP_SERVICES := api bot

.PHONY: up start restart rebuild stop logs ps import-sqlite

up:
	$(COMPOSE) build api
	$(COMPOSE) up -d --no-build --wait $(APP_SERVICES)

start: up

restart:
	$(COMPOSE) restart $(APP_SERVICES)

rebuild:
	$(COMPOSE) build api
	$(COMPOSE) up -d --no-deps --no-build --force-recreate --wait $(APP_SERVICES)

stop:
	$(COMPOSE) stop $(APP_SERVICES)

logs:
	$(COMPOSE) logs --follow $(APP_SERVICES)

ps:
	$(COMPOSE) ps

import-sqlite:
	$(COMPOSE) build api
	$(COMPOSE) up -d --wait db
	$(COMPOSE) --profile tools run --rm --no-deps sqlite-import
