# Kite Algo frontend

[Developer guide](../documents/development.md) · [Component map](../documents/codebase-map.md) · [Contribution guide](../CONTRIBUTING.md)

The Next.js app displays quotes, strategies, approvals, Practice and live holdings, the journal and research tools. The backend owns order authorization and accounting.

## Work on a component

From this folder, use Node.js 22 and npm.

```sh
npm ci
npx vitest run features/strategies/components/sdk-import.test.tsx
npx eslint features/strategies/components/sdk-import-panel.tsx
npx tsc --noEmit
```

The focused test uses mocked requests. For a browser session use a **local development** API and market runtime. The [rewrites](next.config.ts) forward `/api` to FastAPI and `/ws` to the Go runtime. The local Compose stack maps the market runtime to host port 18780.

```sh
BACKEND_INTERNAL_URL=http://localhost:18777 MARKET_RUNTIME_URL=http://localhost:18780 npm run dev
```

Open the URL printed by Next.js. When running the entire [development stack](../compose.dev.yml) in Docker, use port 13000 and skip the separate dev server.

## Where to edit

- [App routes](app/) select a page. [Feature folders](features/) contain components, data hooks and tests.
- [Shared components](components/) and [theme variables](app/globals.css) define typography, colours and interaction states. Reserve the live accent for real-money actions.
- [Hosted strategies](features/strategies/) and the [typed client](lib/hosted-strategies/) cover the strategy editor, requests and reports.

Test with empty, loading, stale and error states. Check mobile and desktop layouts, dark and light themes, keyboard focus and the accessible names of actions. Keep Practice and live requests scoped independently. A missing value should remain distinguishable from zero.
