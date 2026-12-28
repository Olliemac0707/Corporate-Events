# Research architecture

| Layer | Responsibility | Public code |
| --- | --- | --- |
| Protocol and acquisition | Check frozen source bytes and Git identity. Schedule canonical SEC URLs with bounded attempts and bytes, backoff and content-addressed caching. | [Protocol validator](../tools/corporate_events/phase2.py) · [SEC census](../tools/corporate_events/sec_census.py) |
| Filing frame and discovery | Replay pinned indexes, retain accession conflicts and extract exact source spans. Separate filing records, textual mentions and economic actions. | [Frame and acquisition preview](../tools/corporate_events/offline_research/README.md) · [Parser](../tools/corporate_events/event_parsers.py) |
| Evidence and review | Verify action scope, amendments, repetition, dated public availability of the decisive text and historical ordinary-share identity. Independent review precedes eligibility. | [Study protocols](../protocols/corporate-event-alpha-v1/) · [Review tools](../tools/corporate_events/) |
| Economic measurement | Align trading sessions, stock and benchmark marks, distributions and terminal proceeds. Refuse incomplete synthetic windows. | [Synthetic return engine](../tools/corporate_events/offline_research/synthetic_returns.py) |
| Inference | Compare candidate variance estimators under invented dependence while preserving equal action weighting. | [Statistical methodology](STATISTICAL_METHODOLOGY.md) |

The offline acquisition preview grants zero request or byte authority. The public clone uses synthetic fixtures. Historical replay depends on privately retained caches, evidence and receipts, with institutional terms governing access and publication.

The original announcement design uses the first eligible open after both public availability and classification plus the registered buffer. A separate provisional filing-disclosure study would require proof of an SEC public-by day and a verifiable next-session closing-auction boundary. Prior publicity would be recorded. Acceptance timestamps, index dates and archive membership alone cannot prove when qualifying text became public.

Licensed observations, evidence packets, reviewer decisions, credentials and outcome records stay private. Public progress is aggregate.
