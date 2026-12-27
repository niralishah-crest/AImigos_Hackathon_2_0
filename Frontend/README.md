# IntegrationAtlas frontend

Chat UI for asking questions about SIEM, SOAR and observability integrations, with citations back to the source files.

## Run it

```bash
npm install
npm run dev
```

Without a backend the app uses mock data from `src/api/mock`, and the header shows "Mock data". To use the real backend:

```bash
cp .env.example .env.local
# then set VITE_API_BASE_URL=http://localhost:8000
```

## Pages

- **Ask** (`#/ask`): sample questions on the left, conversation in the middle, trace panel on the right when you click "Trace" on an answer
- **Sources** (`#/sources`): configured data sources, their last indexing run, and how to add a new one through config
- **Runs** (`#/runs`): every question and indexing run with tokens, cost and the step-by-step trace

## Backend contract

See [API_CONTRACT.md](./API_CONTRACT.md). The types in `src/types/api.ts` match it.

## Layout

```
src/
  api/client.ts         fetch wrapper, switches to mocks when VITE_API_BASE_URL is unset
  api/mock/             canned answers for the sample questions
  types/api.ts          response types (the contract in code)
  components/           answer rendering, citations, blocks, trace panel
  pages/                Ask, Sources, Runs
  styles/app.css        all component styles; tokens live in index.css
```
