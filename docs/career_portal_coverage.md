# Career portal and direct integration audit — 10 December 2026

All **106 distinct approved employers** audited, including the **72 previously pending**. The production registry had 107 records because `walmart` duplicates Walmart Global Tech. The applied revision-8 migration merged that duplicate, retains the original canonical ID/imported priority, preserves its current Tier 2 choice, and adds Walmart, Sixth Sense and 6 Sense aliases. No historical jobs reference the duplicate ID. All 2,844 jobs, 3,128 observations, 147 notification records, 2,088 baselines, 58 legacy seen records and three watches were preserved.

**79 verified official portal URLs; 35 enabled verified direct integrations; 71 employers pending direct integration.** 84 candidate portals were reachable during this bounded audit; 22 were blocked, unavailable or otherwise not verifiable. Reachability alone does not establish ownership. Existing verified portal evidence is retained when live access fails. Enabled integration count is separate from successful runtime retrieval. All existing integrations are preserved.

6sense is newly verified: the official careers page embeds an OpenRoles code island with Greenhouse fallback text and board `6sense`. The documented public Greenhouse feed returned 38/38 jobs, unique canonical posting IDs, application URLs, descriptions and locations. Experience requirements are parsed only when published. This uses the existing adapter at 180-minute cadence; initial vacancies are baseline-suppressed.

Salesforce and Walmart portals are verified and both employers remain active in general discovery. Their Workday search endpoints returned two distinct 20-job pages (first-page totals 542 and 678 for the tested software-engineer text). Subsequent pages return total=0 despite containing jobs; a reusable adapter would need to retain the first total and verify exhaustion, duplicates and all detail pages. The public sitemaps expose only 100 URLs per response and are not evidence of full coverage. Sample public job pages supply JSON-LD employer/requisition/location metadata, but full technical-detail/experience retrieval was not verified. The Walmart catalogue includes retail/Sam’s Club roles, so it cannot be labeled Global Tech wholesale. No Workday integration is enabled.

A shared Workday adapter is technically plausible, but enabling it now does not pass the requested access, identity, completeness and resource gates: public CXS is not a documented integration contract, both tested search result sets exceed the 450-posting additional-board budget before detail hydration, employer/subsidiary mappings need review, and permission is not established for automated recurring retrieval. Walmart’s published careers terms restrict automated navigation/search. Salesforce’s Program Agreement restricts automated collection where that agreement applies; applicability to this tenant needs clarification. No access workaround, login, proxy, CAPTCHA or facet-refresh endpoint was used. Robots allow public posting paths, which alone is not permission for recurring integration.

Sources: [6sense careers](https://6sense.com/about-us/join-us), [Greenhouse public API](https://docs.greenhouse.io/job-board.html), [Walmart careers terms](https://careers.walmart.com/us/en/home/resources/terms-and-conditions), [Salesforce agreement](https://www.salesforce.com/company/legal/program-agreement/). Raw bounded research evidence: [portal audit](career_portal_audit.json), [priority metadata](priority_ats_investigation.json), [Workday probe](workday_public_probe.json).

Broad London/Dublin and global remote discovery no longer requires company approval. India onsite/hybrid stays approved-company-only. Pauses, removals and permanent exclusions still apply; direct ATS sources still require approved verified mappings. Source-provided geography and timezone evidence determines eligibility from India. Unknown sponsorship and salary remain reviewable. USD 100k+ annual remote pay and INR 50L/40L fixed preferences are ranked without applying a US-specific or location-adjusted band to India. Contractor and employee labels are kept separate. Existing source attribution and application links are retained.

Live discovery verified 25 London/Dublin candidates (22 unregistered employers) and 10 India-accessible remote candidates from unregistered employers, including five contractor opportunities. These are candidate-policy results, not independently verified employer/job facts or promises of sponsorship/salary. Other sampled feeds had no actionable matches; their raw catalogues were not treated as India-eligible. [Live results](open_discovery_live_validation.json).

Resource controls: one existing 0.1-vCPU/256-MB instance, pool maximum two connections, hourly polling, bounded source concurrency, no paid provider keys. Rejected catalogue entries retain compact policy evidence instead of full descriptions, preserving eligibility-change and pending-delivery safeguards. Three existing channels/watches and Gmail settings remain. Cross-source identity/durable outbox remain; managed regional delivery suppresses repeat delivery of a canonical vacancy across watches.

| Company | Official portal evidence | Live audit | Enabled direct integration |
|---|---|---|---|
| 1mind | Verified — https://www.1mind.com/careers | Reachable | ashby/1mind |
| 6sense | Verified — https://6sense.com/about-us/join-us | Reachable | greenhouse/6sense |
| Adobe | Verified — https://careers.adobe.com/us/en | Reachable | Pending; general discovery |
| Adyen | Candidate — https://careers.adyen.com/vacancies | Reachable | Pending; general discovery |
| AiPrise | Verified — https://www.aiprise.com/careers | Reachable | ashby/aiprise |
| Airbnb | Verified — https://careers.airbnb.com/positions/ | Reachable | greenhouse/airbnb |
| Amazon | Verified — https://www.amazon.jobs/en/ | Reachable | Pending; general discovery |
| Apollo.io | Verified — https://www.apollo.io/careers | Reachable | ashby/apollo |
| Apple | Candidate — https://jobs.apple.com/en-in/search | Reachable | Pending; general discovery |
| Arcesium | Candidate — https://www.arcesium.com/careers/ | Unavailable / restricted / unverified | Pending; general discovery |
| Arista Networks | Verified — https://www.arista.com/en/careers | Reachable | smartrecruiters/AristaNetworks |
| Atlassian | Verified — https://www.atlassian.com/company/careers/all-jobs | Reachable | Pending; general discovery |
| Autodesk | Candidate — https://www.autodesk.com/careers | Unavailable / restricted / unverified | Pending; general discovery |
| Automattic | Verified — https://automattic.com/work-with-us/ | Reachable | Pending; general discovery |
| Binance | Candidate — https://www.binance.com/en/careers/job-openings | Unavailable / restricted / unverified | Pending; general discovery |
| BitGo | Candidate — https://www.bitgo.com/company/careers | Unavailable / restricted / unverified | Pending; general discovery |
| Broadcom | Verified — https://www.broadcom.com/company/careers | Reachable | Pending; general discovery |
| BrowserStack | Verified — https://www.browserstack.com/careers | Reachable | Pending; general discovery |
| Buffer | Verified — https://buffer.com/journey | Reachable | Pending; general discovery |
| Cartesia | Verified — https://www.cartesia.ai/careers | Reachable | ashby/cartesia |
| Citadel Securities | Verified — https://www.citadelsecurities.com/careers/open-opportunities/ | Unavailable / restricted / unverified | Pending; general discovery |
| ClickHouse | Candidate — https://clickhouse.com/company/careers | Unavailable / restricted / unverified | Pending; general discovery |
| Cloudflare | Verified — https://www.cloudflare.com/careers/jobs/ | Reachable | Pending; general discovery |
| Cohesity | Candidate — https://www.cohesity.com/company/careers/ | Unavailable / restricted / unverified | Pending; general discovery |
| Coinbase | Verified — https://www.coinbase.com/en-in/careers/positions | Reachable | greenhouse/coinbase |
| Confluent | Verified — https://www.ibm.com/careers/search?q=confluent | Reachable | Pending; general discovery |
| Coupang | Verified — https://www.coupang.jobs/en/jobs/ | Reachable | Pending; general discovery |
| CRED | Verified — https://careers.cred.club/ | Reachable | Pending; general discovery |
| CrowdStrike | Verified — https://www.crowdstrike.com/en-us/careers/ | Reachable | Pending; general discovery |
| D. E. Shaw | Verified — https://www.deshawindia.com/careers | Reachable | Pending; general discovery |
| Da Vinci | Candidate — https://www.davincitrading.com/careers/ | Unavailable / restricted / unverified | Pending; general discovery |
| Databricks | Verified — https://www.databricks.com/company/careers/open-positions | Reachable | Pending; general discovery |
| Datadog | Candidate — https://careers.datadoghq.com/ | Reachable | Pending; general discovery |
| Deel | Verified — https://www.deel.com/careers/ | Reachable | Pending; general discovery |
| DevRev | Candidate — https://devrev.ai/careers | Unavailable / restricted / unverified | Pending; general discovery |
| Disney (India) | Candidate — https://www.disneycareers.com/en/search-jobs | Unavailable / restricted / unverified | Pending; general discovery |
| DocuSign | Verified — https://careers.docusign.com/careers-home/jobs | Reachable | Pending; general discovery |
| DoorDash | Candidate — https://careersatdoordash.com/jobs/software-engineer-backend/8430119/ | Reachable | greenhouse/doordashindia |
| Druva | Verified — https://www.druva.com/why-druva/explore/careers | Reachable | greenhouse/druva |
| DualEntry | Verified — https://www.dualentry.com/careers | Reachable | ashby/dualentry |
| Elastic | Candidate — https://www.elastic.co/about/careers | Reachable | Pending; general discovery |
| Emergent | Verified — https://emergent.sh/ | Reachable | Pending; general discovery |
| Everis (Pebble) | Verified — https://everis.ai/careers | Reachable | ashby/everis |
| Figma | Verified — https://www.figma.com/careers/ | Reachable | greenhouse/figma |
| Fireblocks | Verified — https://www.fireblocks.com/careers/ | Reachable | greenhouse/fireblocks |
| Fivetran | Verified — https://www.fivetran.com/careers | Reachable | greenhouse/fivetran |
| GitLab | Candidate — https://about.gitlab.com/jobs/all-jobs/ | Unavailable / restricted / unverified | Pending; general discovery |
| Glean | Verified — https://www.glean.com/careers | Reachable | greenhouse/gleanwork |
| Google | Verified — https://www.google.com/about/careers/applications/ | Unavailable / restricted / unverified | Pending; general discovery |
| Grafana Labs | Verified — https://job-boards.greenhouse.io/grafanalabs/ | Reachable | greenhouse/grafanalabs |
| Graviton Research Capital | Candidate — https://www.gravitonresearch.com/careers | Reachable | Pending; general discovery |
| Groww | Verified — https://groww.in/careers | Reachable | greenhouse/groww |
| Harness | Verified — https://www.harness.io/company/jobs | Reachable | greenhouse/harnessinc |
| IMC Trading | Verified — https://www.imc.com/us/careers | Reachable | greenhouse/imc |
| Intuit | Verified — https://www.intuit.com/careers/ | Reachable | Pending; general discovery |
| JioHotstar | Candidate — https://www.jiostar.com/careers/ | Unavailable / restricted / unverified | Pending; general discovery |
| Juspay | Verified — https://juspay.io/careers | Reachable | Pending; general discovery |
| Kong | Verified — https://careers.konghq.com/ | Unavailable / restricted / unverified | Pending; general discovery |
| LinkedIn | Verified — https://careers.linkedin.com/ | Reachable | Pending; general discovery |
| Meesho | Candidate — https://www.meesho.io/jobs | Unavailable / restricted / unverified | Pending; general discovery |
| Meta | Verified — https://www.metacareers.com/jobsearch/ | Reachable | Pending; general discovery |
| Microsoft | Verified — https://careers.microsoft.com/v2/global/en/home.html | Reachable | Pending; general discovery |
| Millennium Management | Verified — https://www.mlp.com/careers/ | Reachable | Pending; general discovery |
| Moloco | Verified — https://www.moloco.com/company/careers | Reachable | greenhouse/moloco |
| MongoDB | Verified — https://www.mongodb.com/company/careers | Reachable | Pending; general discovery |
| Navi | Verified — https://navi.com/careers | Reachable | Pending; general discovery |
| Nutanix | Verified — https://careers.nutanix.com/en/ | Reachable | Pending; general discovery |
| NVIDIA | Verified — https://www.nvidia.com/en-us/about-nvidia/careers/ | Reachable | Pending; general discovery |
| Optiver | Verified — https://www.optiver.com/join-us/jobs/ | Reachable | Pending; general discovery |
| Oracle | Candidate — https://www.oracle.com/careers/ | Unavailable / restricted / unverified | Pending; general discovery |
| Palo Alto Networks | Verified — https://jobs.paloaltonetworks.com/en | Reachable | Pending; general discovery |
| PhonePe | Verified — https://www.phonepe.com/careers/ | Reachable | Pending; general discovery |
| Plaid | Verified — https://plaid.com/careers/ | Reachable | ashby/plaid |
| PostHog | Candidate — https://posthog.com/careers | Reachable | Pending; general discovery |
| Postman | Verified — https://www.postman.com/company/careers/open-positions/ | Reachable | Pending; general discovery |
| Quadeye | Verified — https://www.quadeye.com/jobs | Reachable | Pending; general discovery |
| Qube Research & Technologies | Candidate — https://www.qube-rt.com/careers/ | Unavailable / restricted / unverified | Pending; general discovery |
| Railway | Candidate — https://railway.com/careers | Reachable | Pending; general discovery |
| Render | Verified — https://render.com/careers | Reachable | ashby/render |
| Rippling | Verified — https://www.rippling.com/careers/open-roles | Reachable | Pending; general discovery |
| Robinhood | Verified — https://careers.robinhood.com/ | Reachable | greenhouse/robinhood |
| Rox | Verified — https://www.rox.com/careers | Reachable | ashby/Rox-Data-Corp |
| Rubrik | Candidate — https://www.rubrik.com/company/careers | Unavailable / restricted / unverified | Pending; general discovery |
| Salesforce | Verified — https://salesforce.wd12.myworkdayjobs.com/External_Career_Site | Reachable | Pending; general discovery |
| Sardine | Verified — https://www.sardine.ai/careers | Reachable | Pending; general discovery |
| Sarvam AI | Verified — https://www.sarvam.ai/careers | Reachable | ashby/sarvam |
| SentinelOne | Candidate — https://www.sentinelone.com/careers/ | Unavailable / restricted / unverified | Pending; general discovery |
| ServiceNow | Verified — https://careers.servicenow.com/jobs/ | Reachable | Pending; general discovery |
| Snowflake | Verified — https://careers.snowflake.com/us/en | Reachable | Pending; general discovery |
| Socure | Verified — https://www.socure.com/company/careers | Reachable | ashby/socure |
| Sprinklr | Verified — https://www.sprinklr.com/careers/ | Reachable | Pending; general discovery |
| Stripe | Verified — https://stripe.com/careers/search | Reachable | Pending; general discovery |
| Supabase | Verified — https://supabase.com/careers | Reachable | ashby/supabase |
| Temporal | Verified — https://temporal.io/careers | Reachable | ashby/temporal |
| ThoughtSpot | Verified — https://www.thoughtspot.com/careers | Reachable | Pending; general discovery |
| Tower Research Capital | Verified — https://tower-research.com/open-positions/ | Reachable | greenhouse/towerresearchcapital |
| Twilio | Candidate — https://www.twilio.com/en-us/company/jobs | Unavailable / restricted / unverified | Pending; general discovery |
| Uber | Verified — https://jobs.uber.com/en/jobs/ | Reachable | Pending; general discovery |
| UiPath | Verified — https://www.uipath.com/careers | Reachable | ashby/uipath |
| Walmart Global Tech | Verified — https://walmart.wd504.myworkdayjobs.com/en-US/WalmartExternal | Reachable | Pending; general discovery |
| WorkOS | Verified — https://workos.com/careers | Reachable | ashby/workos |
| YugabyteDB | Verified — https://www.yugabyte.com/careers/ | Reachable | greenhouse/yugabyte |
| Zapier | Verified — https://zapier.com/jobs | Reachable | ashby/zapier |
| Zepto | Candidate — https://www.zeptonow.com/ | Unavailable / restricted / unverified | Pending; general discovery |
| Zeta | Verified — https://www.zeta.tech/us/careers/ | Reachable | lever/zeta |
| Zomato | Candidate — https://www.zomato.com/careers | Unavailable / restricted / unverified | Pending; general discovery |
