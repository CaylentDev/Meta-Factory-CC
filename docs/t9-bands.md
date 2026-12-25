# T9 bands: how often they are wrong

Measured on generated history, 60 fresh seeds of 180 days each (54,000 metric checks). The seeds were not used to choose
the settings, except `rows_loaded.min_spread`, which was lowered from 5 to 2 after seeing this table.

| | Result |
| --- | --- |
| False incidents on healthy data | 4, all in `rows_loaded` on Mondays or month ends |
| A 40 percent drop in rows is caught | every time on normal days, Mondays, month ends and weekends; 60 percent of holidays |

Holidays are weaker because there are about 11 a year, so the band is still learning or wide. The hard limits apply
regardless. Generated data is tidier than real data, so expect more noise in live use, and tune `bands.yaml` then.
