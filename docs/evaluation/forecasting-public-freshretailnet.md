# Public data: not this store's performance

B1 is the 28-day moving average, B2 the same-weekday average; `poisson` and `tweedie` are LightGBM. Chosen on validation: model `tweedie`, baseline `B2`.

## Data

| Item | Value |
|---|---|
| series | 500 |
| days | 97 |
| from | 2024-03-28 |
| to | 2024-07-02 |
| stockout_days_excluded | 21199 |
| test_rows_scored | 8002 |
| test_rows_excluded | 5998 |
| source | PUBLIC |
| files | train.parquet, eval.parquet |

## Settings

| Setting | Value |
|---|---|
| horizon | 7 |
| lead_time_days_for_wape | 3 |
| folds | 4 |
| validation_origins | ['2024-05-07', '2024-05-14', '2024-05-21', '2024-05-28'] |
| test_origins | ['2024-06-04', '2024-06-11', '2024-06-18', '2024-06-25'] |
| lightgbm | {'learning_rate': 0.05, 'num_leaves': 31, 'min_data_in_leaf': 20, 'seed': 42, 'deterministic': True, 'force_col_wise': True, 'num_threads': 1, 'verbosity': -1, 'rounds': 200} |
| objectives_tried | ['poisson', 'tweedie'] |
| features | ['latest', 'lag7', 'lag14', 'lag28', 'mean7', 'std7', 'valid7', 'mean28', 'std28', 'valid28', 'weekday', 'week', 'month', 'price', 'discounted28', 'product', 'category', 'horizon'] |

## Validation (used to choose)

| Model | Rows | MAE | RMSE | WAPE | Bias | Lead-time WAPE |
|---|---|---|---|---|---|---|
| B1 | 8129 | 0.3722 | 0.6286 | 0.3844 | -0.0237 | 0.3216 |
| B2 | 8129 | 0.3801 | 0.6196 | 0.3926 | -0.0167 | 0.3083 |
| poisson | 8129 | 0.3397 | 0.5561 | 0.3508 | 0.0121 | 0.2655 |
| tweedie | 8129 | 0.3380 | 0.5529 | 0.3491 | -0.0054 | 0.2643 |

## Test (not used for any choice)

| Model | Rows | MAE | RMSE | WAPE | Bias | Lead-time WAPE |
|---|---|---|---|---|---|---|
| B1 | 8002 | 0.4151 | 0.6909 | 0.3838 | -0.0620 | 0.3186 |
| B2 | 8002 | 0.4314 | 0.7253 | 0.3988 | -0.0619 | 0.3324 |
| tweedie | 8002 | 0.3785 | 0.6184 | 0.3499 | -0.0563 | 0.2767 |

## Gate

Track P: **passed**. Relative lead-time WAPE improvement over the baseline: 0.1677. Weekly folds won: 4 of 4.

| Check | Met |
|---|---|
| lead_time_wape_at_least_5_percent_lower | yes |
| better_in_most_weekly_folds | yes |

No model from this data can be activated in the store.

## WAPE by days ahead

| Days ahead | B1 | B2 | tweedie |
|---|---|---|---|
| 1 | 0.3869 | 0.4113 | 0.3466 |
| 2 | 0.3870 | 0.4012 | 0.3432 |
| 3 | 0.3777 | 0.3965 | 0.3519 |
| 4 | 0.3763 | 0.4070 | 0.3411 |
| 5 | 0.3908 | 0.4291 | 0.3652 |
| 6 | 0.3704 | 0.3693 | 0.3501 |
| 7 | 0.3989 | 0.3752 | 0.3507 |

## Lead-time WAPE by sales volume

| Group | B1 | B2 | tweedie |
|---|---|---|---|
| slow | 0.3503 | 0.3753 | 0.3393 |
| medium | 0.3494 | 0.3628 | 0.3198 |
| fast | 0.2984 | 0.3091 | 0.2432 |

## Lead-time WAPE by category

| Category | B1 | B2 | tweedie |
|---|---|---|---|
| 3 | 0.4619 | 0.4579 | 0.4946 |
| 4 | 0.2512 | 0.2856 | 0.2398 |
| 5 | 0.4277 | 0.4280 | 0.4101 |
| 6 | 0.9932 | 0.8514 | 0.8912 |
| 7 | 0.4065 | 0.4249 | 0.3816 |
| 8 | 0.2857 | 0.3226 | 0.2784 |
| 10 | 0.4206 | 0.4086 | 0.3326 |
| 11 | 0.4493 | 0.4524 | 0.2397 |
| 14 | 0.2964 | 0.3475 | 0.3058 |
| 15 | 0.3419 | 0.3235 | 0.2840 |
| 16 | 0.3286 | 0.3498 | 0.3208 |
| 18 | 0.3368 | 0.3997 | 0.3509 |
| 20 | 0.2382 | 0.2805 | 0.2240 |
| 21 | 0.2332 | 0.2587 | 0.2210 |
| 22 | 0.2140 | 0.3077 | 0.2123 |
| 23 | 0.3516 | 0.3575 | 0.4052 |
| 24 | 0.3444 | 0.3702 | 0.3032 |
| 25 | 0.4070 | 0.4293 | 0.2113 |
| 28 | 0.2791 | 0.2739 | 0.2854 |
| 29 | 0.9140 | 0.6574 | 0.4329 |
| 30 | 0.4756 | 0.3475 | 0.3498 |
| 31 | 0.3624 | 0.3767 | 0.2836 |

Per series (mean absolute error): model better for 366, worse for 125. Volume groups that would use the baseline, decided on validation: none.

## Inventory simulation

Stockout days in the data have no simulated demand, so simulated stockouts may be understated.

| Scenario | Forecast | fill_rate | stockout_days | average_inventory | expired_units | orders |
|---|---|---|---|---|---|---|
| middle | model | 0.9736 | 230 | 2.6994 | 2896.4395 | 11730 |
| middle | baseline | 0.9548 | 335 | 2.6400 | 2959.5155 | 11136 |
| lead_days=1 | model | 0.9823 | 73 | 2.5294 | 2572.0243 | 11632 |
| lead_days=1 | baseline | 0.9660 | 162 | 2.4834 | 2614.4922 | 11085 |
| lead_days=4 | model | 0.9388 | 615 | 2.8211 | 3481.0514 | 11714 |
| lead_days=4 | baseline | 0.9209 | 700 | 2.7186 | 3440.1215 | 11407 |
| shelf_life_days=2 | model | 0.9574 | 531 | 2.1042 | 10945.0041 | 13520 |
| shelf_life_days=2 | baseline | 0.9393 | 632 | 2.0382 | 10591.4661 | 13319 |
| shelf_life_days=10 | model | 0.9753 | 197 | 2.8995 | 682.4455 | 10467 |
| shelf_life_days=10 | baseline | 0.9579 | 291 | 2.8354 | 704.5457 | 10054 |
| start_stock_days=0 | model | 0.9231 | 729 | 2.5663 | 2806.6960 | 11551 |
| start_stock_days=0 | baseline | 0.9050 | 836 | 2.5037 | 2851.6530 | 10960 |
| start_stock_days=7 | model | 0.9452 | 449 | 3.1564 | 4497.8459 | 9961 |
| start_stock_days=7 | baseline | 0.9258 | 559 | 3.0898 | 4500.3374 | 9423 |
| safety_stock_days=0 | model | 0.9471 | 730 | 1.8958 | 1879.6602 | 11012 |
| safety_stock_days=0 | baseline | 0.9215 | 916 | 1.8481 | 1926.2990 | 10442 |
| safety_stock_days=3 | model | 0.9811 | 59 | 4.3257 | 5755.0268 | 12477 |
| safety_stock_days=3 | baseline | 0.9686 | 108 | 4.2505 | 5756.1825 | 11923 |

**Inconclusive:** whether the model is better changes between scenarios.

### Assumptions

| Input | Value | Source |
|---|---|---|
| lead_days | 2 | assumed |
| shelf_life_days | 5 | assumed |
| start_stock_days | 3 | assumed |
| safety_stock_days | 1 | assumed |

## Treatment of stockout days

1327 high-selling days were hidden on purpose and scored against the truth.

| Treatment | B1 | LightGBM (poisson) |
|---|---|---|
| excluded | 0.3048 | 0.2664 |
| filled | 0.3066 | 0.2664 |

Filling in is clearly better: no. The pipeline excludes stockout days.

## Limitations

- The forecast target is units sold, which understates demand when stock runs short.

- Excluding sell-out days removes some high-demand days, so forecasts may run low.

- The dataset has no stock quantities, batches, expiry dates, costs, lead times, wastage or returns; the simulation values are assumptions and results are in the dataset's units.

- Its stockout flag covers 06:00 to 22:00 only, unlike the store's definition.
