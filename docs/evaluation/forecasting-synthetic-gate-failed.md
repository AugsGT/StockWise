# Synthetic data: shows only that the pipeline runs

B1 is the 28-day moving average, B2 the same-weekday average; `poisson` and `tweedie` are LightGBM. Chosen on validation: model `tweedie`, baseline `B1`.

## Data

| Item | Value |
|---|---|
| series | 150 |
| days | 365 |
| from | 2025-12-02 |
| to | 2026-12-01 |
| stockout_days_excluded | 7319 |
| test_rows_scored | 3426 |
| test_rows_excluded | 774 |
| source | SYNTHETIC |

## Settings

| Setting | Value |
|---|---|
| horizon | 7 |
| lead_time_days_for_wape | 3 |
| folds | 4 |
| validation_origins | ['2026-10-06', '2026-10-13', '2026-10-20', '2026-10-27'] |
| test_origins | ['2026-11-03', '2026-11-10', '2026-11-17', '2026-11-24'] |
| lightgbm | {'learning_rate': 0.05, 'num_leaves': 31, 'min_data_in_leaf': 20, 'seed': 42, 'deterministic': True, 'force_col_wise': True, 'num_threads': 1, 'verbosity': -1, 'rounds': 200} |
| objectives_tried | ['poisson', 'tweedie'] |
| features | ['latest', 'lag7', 'lag14', 'lag28', 'mean7', 'std7', 'valid7', 'mean28', 'std28', 'valid28', 'weekday', 'week', 'month', 'price', 'discounted28', 'product', 'category', 'horizon'] |

## Validation (used to choose)

| Model | Rows | MAE | RMSE | WAPE | Bias | Lead-time WAPE |
|---|---|---|---|---|---|---|
| B1 | 3558 | 0.9400 | 1.3954 | 0.8209 | -0.0044 | 0.5289 |
| B2 | 3558 | 0.9731 | 1.4757 | 0.8498 | 0.0017 | 0.5904 |
| poisson | 3558 | 0.9030 | 1.3248 | 0.7887 | 0.0123 | 0.5119 |
| tweedie | 3558 | 0.8991 | 1.3275 | 0.7852 | -0.0016 | 0.5094 |

## Test (not used for any choice)

| Model | Rows | MAE | RMSE | WAPE | Bias | Lead-time WAPE |
|---|---|---|---|---|---|---|
| B1 | 3426 | 0.9840 | 1.6067 | 0.8698 | -0.0301 | 0.6140 |
| B2 | 3426 | 0.9878 | 1.6125 | 0.8732 | -0.0291 | 0.6102 |
| tweedie | 3426 | 0.9373 | 1.5385 | 0.8285 | -0.0453 | 0.5843 |

## Gate

Track S: **not passed**. Relative lead-time WAPE improvement over the baseline: 0.0484. Weekly folds won: 4 of 4.

| Check | Met |
|---|---|
| lead_time_wape_at_least_5_percent_lower | no |
| better_in_most_weekly_folds | yes |
| bias_no_worse_by_more_than_2_points | yes |
| simulation_rule | yes |

No model from this data can be activated in the store.

## WAPE by days ahead

| Days ahead | B1 | B2 | tweedie |
|---|---|---|---|
| 1 | 0.9878 | 0.9068 | 0.8961 |
| 2 | 1.0134 | 0.9584 | 0.9657 |
| 3 | 0.7820 | 0.8117 | 0.7609 |
| 4 | 0.7142 | 0.7405 | 0.6923 |
| 5 | 0.8432 | 0.9404 | 0.8822 |
| 6 | 0.9328 | 0.9435 | 0.8649 |
| 7 | 1.0265 | 0.9713 | 0.9027 |

## Lead-time WAPE by sales volume

| Group | B1 | B2 | tweedie |
|---|---|---|---|
| slow | 1.3168 | 1.3183 | 1.2045 |
| medium | 0.8008 | 0.8110 | 0.7322 |
| fast | 0.4944 | 0.4864 | 0.4833 |

## Lead-time WAPE by category

| Category | B1 | B2 | tweedie |
|---|---|---|---|
| 1 | 0.5047 | 0.5058 | 0.5146 |
| 2 | 0.4314 | 0.4603 | 0.3857 |
| 3 | 0.6603 | 0.6414 | 0.6084 |
| 4 | 0.8672 | 0.8206 | 0.8438 |
| 5 | 0.6024 | 0.5806 | 0.5990 |
| 6 | 0.5699 | 0.5243 | 0.4864 |
| 7 | 0.5788 | 0.6052 | 0.6127 |
| 8 | 0.7127 | 0.6767 | 0.6730 |
| 9 | 0.6359 | 0.6538 | 0.6130 |
| 10 | 0.6754 | 0.7072 | 0.6140 |

Per series (mean absolute error): model better for 83, worse for 66. Volume groups that would use the baseline, decided on validation: none.

## Inventory simulation

Stockout days in the data have no simulated demand, so simulated stockouts may be understated.

| Scenario | Forecast | fill_rate | stockout_days | average_inventory | expired_units | orders | average_inventory_value | expired_value |
|---|---|---|---|---|---|---|---|---|
| store inputs | model | 0.9144 | 127 | 6.5372 | 361.4400 | 1359 | 2795.0889 | 811.6761 |
| store inputs | baseline | 0.9070 | 130 | 6.5139 | 373.6400 | 1247 | 2783.7156 | 836.6025 |

The simulation verdict is the same in every scenario: model better.

### Assumptions

| Input | Value | Source |
|---|---|---|
| lead_days | per product | recorded supplier setting, else store default |
| shelf_life_days | per product | recorded: median expiry minus receipt date |
| start_stock | per product | recorded balance |
| safety_stock | per product | recorded product setting |
| pack_and_minimum | per product | recorded supplier link |
| delivery | on time and complete | assumed |
| unmet_demand | lost | assumed |
| issue_order | oldest expiry first | assumed |

## Treatment of stockout days

8010 high-selling days were hidden on purpose and scored against the truth.

| Treatment | B1 | LightGBM (poisson) |
|---|---|---|
| excluded | 0.5007 | 0.4921 |
| filled | 0.4931 | 0.4864 |

Filling in is clearly better: no. The pipeline excludes stockout days.

## Limitations

- The forecast target is units sold, which understates demand when stock runs short.

- Excluding sell-out days removes some high-demand days, so forecasts may run low.
