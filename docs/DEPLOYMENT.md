# Deploying IntegrationAtlas

The UI runs on Vercel. The API runs on Render's free plan as a Docker service, defined in `render.yaml`.

## 1. Publish the knowledge store

The database is not in git. The Docker build downloads it from a GitHub release.

```bash
uv run atlas export-db
```

This writes `data/deploy/atlas.db.gz` without questions, answers and traces, and prints its checksum. Your own database is not changed.

1. Put the checksum in `render.yaml` as `ATLAS_DB_SHA256`.
2. Create a GitHub release with the tag `demo-db` and attach the file. The repository is public, so the file is public too.

## 2. Create the API on Render

1. Commit and push `Dockerfile`, `.dockerignore`, `render.yaml`, `deploy/`, `src/` and `config/`.
2. In Render, select **New > Blueprint**, then the repository and the branch.
3. Enter `ANTHROPIC_API_KEY` and `ATLAS_CORS_ORIGINS` (the Vercel URL, without a trailing slash).
4. After the deploy, open `https://<service>.onrender.com/health` and check the counts.

Set a spend limit for the key in the Anthropic Console.

## 3. Connect the UI

In Vercel, set `VITE_API_BASE_URL` to the Render URL and redeploy. The value is read at build time. Without it, the UI shows mock data.

## 4. Keep it awake

A free service sleeps after 15 minutes without traffic. Point an uptime monitor at `/health` every 5 to 10 minutes. Run only this free service in the workspace: the monthly allowance is 750 hours, and a 31-day month uses 744.

`/health` does not call the LLM. Also ask one question from the Vercel URL each day.

## Limits

| Variable | In `render.yaml` | Meaning |
|---|---|---|
| `ATLAS_ASK_PER_MINUTE` | 10 | Questions per client address per minute. Judges on one network can share an address. |
| `ATLAS_ASK_PER_DAY` | 300 | Questions from everyone in 24 hours |

`0` or unset means no limit. The counters reset when the service restarts.

New traces and run history are also lost on every restart, because the free plan has no persistent disk.

## Updating

- **Code:** push, then select **Manual Deploy** in Render.
- **Data:** repeat step 1, replace the release file, push the new checksum, and deploy.
