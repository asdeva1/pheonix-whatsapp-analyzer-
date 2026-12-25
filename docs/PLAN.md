# Build order
1. Sign-in, cases, consent record, audit log (built)
2. "Export chat" import, hashing, conversation viewer, search (built)
3. Analytics and PDF report
4. AI analysis with a self-hosted model: cited message IDs, examiner verification (built, not yet
   tried with a real model)
5. Linked-device connector (built, not yet tried with a real phone): see SERVER.md.
   Legal review and a test with own numbers come before real use

Hosting: the Vercel deployment is for synthetic data only.
For real evidence: single organisation-controlled server, HTTPS, VPN or allow-list, no outbound traffic.
The self-hosted AI model (step 4) cannot run on Vercel.
