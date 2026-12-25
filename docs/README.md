# Documents

| Folder | What is in it |
|---|---|
| [CLAUDE.md](CLAUDE.md) | The rules that never bend, the technical decisions and the working conventions. Start here |
| [architecture/](architecture/) | [How the trading day runs](architecture/orchestrator.md) (the current app). The [build specification](architecture/TradingOS_2.0_Build_Specification.md) and [blueprint](architecture/TradingOS_2.0_Blueprint.md) are the original design: parts of what they describe were later replaced |
| [screener/](screener/) | [Every formula the Screener uses](screener/screener-method.md), [its design](screener/orderblock-analysis.md), [the validation run](screener/screener-validation.md) and [the plan that closed its gaps](screener/screener-gaps-plan-2026-12-06.md) |
| [runbooks/](runbooks/) | Step by step: [first session with real accounts, and what comes before real money](runbooks/first-session.md), [the Screener's first session](runbooks/screener-first-session.md), [restoring the database](runbooks/postgres-restore.md), [restoring to a moment](runbooks/pitr-restore.md), [HTTPS for other devices](runbooks/tls-proxy.md) |
| [design/](design/) | The mock-ups the Today screen was chosen from |
| [licenses/](licenses/) | Notices for code taken from other projects |

## Older names of pages

The web app was regrouped on 24 and 25 December 2026. Every old address still opens the page it became
(`frontend/lib/old-addresses.json`, `old-tabs.json`); the design documents and older notes use the old names.

| An older document says | It is now |
|---|---|
| Paper Desk, Orders & Trades | Trades, and Today while the market is open (the Paper Desk's own pipeline was removed on 15 December 2026) |
| Mission Control | System > Health and Go live |
| Overview | Today |
| Screener: Liquidity Board, Market Overview, Order Block Chart, Journal, Method | Markets > Boards, Overview, Stock; Trades > My trades; Markets > How it works |
| Market Analysis: chart, indicators, options, fundamentals | Markets > Stock |
| Market Analysis: data lake, freshness, holidays, macro, broker check | System > Data |
| Agent Fleet, Agent memory | Agents > Team, Memory |
| Investor Reports | Trades > Reports |
| Settings > Operating values | the page of Settings the value belongs to; "Find a setting" finds it |
| Settings > Broker Config, LLM Providers, Notification Channels | Settings > Brokers, AI models, Alerts |
| Settings > NSE holidays, Macro calendar, F&O universe, System and backups | Settings > NSE calendar, Economic calendar, F&O stocks, Backups |

## Older names in code comments

Comments give the document a decision came from, by the name it had then.

| A comment says | It is now |
|---|---|
| `docs/orchestrator.md` | [architecture/orchestrator.md](architecture/orchestrator.md) |
| `docs/orderblock-analysis.md`, `docs/screener-method.md`, `docs/screener-validation.md` | the same name in [screener/](screener/) |
| Build Spec §n | [architecture/TradingOS_2.0_Build_Specification.md](architecture/TradingOS_2.0_Build_Specification.md) |
| `docs/gap-analysis-2026-10-30.md` and gap numbers (G1, G17…) | working notes, no longer kept here: see below |
| `docs/phase16-…`, `phase17-…`, `phase19-…`, `phase20-…` and backlog item numbers | the same |
| `docs/TradingOS_v0_Frontend_Prompt_Pack.md` and the Build Prompt Pack | the same |
| a dated entry in `docs/CLAUDE.md` | the same (the diary part of that file) |

The working notes were taken out on 24 December 2026. To read one as it was:
`git show 7f7045e:docs/gap-analysis-2026-10-30.md`.
