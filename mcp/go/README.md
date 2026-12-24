# kite-algo MCP

The only MCP server for this app. It is one small Go program that calls the worker API.

To add or change a tool:

1. Edit `internal/catalog/catalog.json` (name, description, required action, input schema; sorted by name).
2. Add its route in `internal/dispatch/table.go` and, if it has arguments, its request in `internal/dispatch/build.go`.
3. For a new tool, add the name to `tests/mcp/fixtures/go_parity_tool_names.json`.
4. Run `go test ./...` here.

Start it from the repository root:

```sh
docker compose -f compose.yml -f compose.mcp-go.yml --profile mcp up -d --build mcp-go
```
