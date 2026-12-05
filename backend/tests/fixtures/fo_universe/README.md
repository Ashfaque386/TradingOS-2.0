# F&O universe fixtures

Trimmed copies of the two public files `src/data/fo_universe.py` reads, kept in their original
layout (column padding included) so the parsers are tested on the real format, offline:

- `fo_mktlots_trimmed.csv`: the header, all six index rows, the "Derivatives on Individual
  Securities" row and seven of the stock rows of NSE's
  <https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv>, downloaded 2026-12-05.
- `nifty_total_market_trimmed.csv`: the header and seven rows of NSE Indices'
  <https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv>, downloaded
  2026-12-05. TMPV is left out on purpose, so one F&O stock is unclassified; ABB is in it and not in
  the trimmed F&O list, so a constituent that is not an F&O stock is ignored.

Lot sizes and sectors change: these files are test data, not a reference.
