# Temporary Render preview — Tender Copilot

## Scope

This is a temporary public portfolio preview of the already-built, file-based Streamlit UI
from queue entry 16. It is not the production deployment and does not replace queue entry 18.

- Render runs only the Streamlit app and synthetic sample data.
- No Postgres database, hybrid/vector search, daily ingestion job, or production worker is
  deployed here.
- The demo seed creates three invented tender records and invented document excerpts.
- The real local snapshot under data/ is excluded from the Docker build context.
- No contacts.json files are generated.
- No model API key or chat spend cap is configured, so public chat remains disabled.
- The CRM path remains a local dry-run file only. There is no live HubSpot connection.
- Free Render storage is ephemeral. Approval records, scores and dry-run files can be lost
  when the instance sleeps, restarts or redeploys. The synthetic seed records are baked into
  the image and are recreated by a new deploy.

## Deploy the preview

1. Sign in to Render and choose New → Blueprint.
2. Connect AlteaMaastricht/tender-copilot.
3. Render reads render.yaml. Confirm tender-copilot-preview uses the Free plan in Frankfurt
   and apply the Blueprint.
4. Wait for the first deploy to finish.
5. Open the generated onrender.com address. The Inbox should show three synthetic tenders.

## Connect tenders.02one.work

Do this only after the generated onrender.com URL works.

1. In Render, open the service Settings → Custom Domains → Add Custom Domain.
2. Add tenders.02one.work. Render will show the verification state and CNAME target.
3. In Cloudflare DNS, add a record:
   - Type: CNAME
   - Name: tenders
   - Target: the exact onrender.com hostname shown by Render
   - Proxy: DNS only (grey cloud) while verifying.
4. Remove any existing AAAA record for the tenders host while configuring the custom domain.
5. Return to Render and press Verify. Wait until Render reports the domain as verified
   and its managed TLS certificate is active.
6. Test https://tenders.02one.work.

Do not change the existing 02one.work root-domain Worker record. Do not invent the CNAME
target; copy the exact hostname shown in the Render dashboard.

## Free-plan limitations

- Render spins down a Free web service after 15 minutes without inbound traffic.
- The next visit wakes it; the spin-up usually takes about one minute.
- The local filesystem is ephemeral; changes to approvals, score files and dry-run records
  are not durable.
- Render grants 750 Free instance hours per workspace each calendar month; included
  bandwidth and build-pipeline limits also apply.
- Free services are for demos and hobby projects, not production.

## Relationship to queue entry 18

Queue entry 18 remains the Hetzner deployment and hybrid-search target. Its production scope
is unchanged: persistent deployment, database, backups, hybrid-search work and the later
daily-job work. The Render preview is a separate, disposable public showcase for the
file-based UI only.
