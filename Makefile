COMPOSE := docker compose --profile mcp

.PHONY: up down logs test

# Build and start the web server and the MCP server.
up:
	mkdir -p outputs .mcp-state
	$(COMPOSE) up -d --build

# Stop and remove both containers (the profile is needed to include the MCP server).
down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail 100

test:
	.venv/bin/python -m unittest tests.test_app tests.test_mcp
