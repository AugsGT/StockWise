"""Turns a backtest result into a Markdown report."""

HEADINGS = {
    "PUBLIC": "Public data: not this store's performance",
    "SYNTHETIC": "Synthetic data: shows only that the pipeline runs",
    "STORE": "Store data",
}


def _number(value):
    if value is None:
        return "not defined"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(_number(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def _scores(results):
    keys = ["rows", "mae", "rmse", "wape", "bias", "lead_time_wape"]
    return _table(
        ["Model", "Rows", "MAE", "RMSE", "WAPE", "Bias", "Lead-time WAPE"],
        [[name, *(values[key] for key in keys)] for name, values in results.items()],
    )


def markdown(result, source):
    data, gate, settings = result["data"], result["gate"], result["settings"]
    model, baseline = result["chosen_objective"], result["baseline"]
    parts = [
        f"# {HEADINGS[source]}",
        "B1 is the 28-day moving average, B2 the same-weekday average; "
        f"`poisson` and `tweedie` are LightGBM. Chosen on validation: model `{model}`, baseline `{baseline}`.",
        "## Data",
        _table(["Item", "Value"], [[key, value] for key, value in data.items()]),
        "## Settings",
        _table(["Setting", "Value"], [[key, value] for key, value in settings.items()]),
        "## Validation (used to choose)",
        _scores(result["validation"]),
        "## Test (not used for any choice)",
        _scores(result["test"]),
        "## Gate",
        f"Track {gate['track']}: **{'passed' if gate['passed'] else 'not passed'}**. "
        f"Relative lead-time WAPE improvement over the baseline: {_number(gate['relative_improvement'])}. "
        f"Weekly folds won: {gate['folds_won']} of {gate['folds']}.",
        _table(["Check", "Met"], [[name, "yes" if ok else "no"] for name, ok in gate["checks"].items()]),
    ]
    if source != "STORE":
        parts.append("No model from this data can be activated in the store.")
    breakdown = result["breakdown"]
    names = list(result["test"])
    for title, key, column in (
        ("WAPE by days ahead", "horizon", "Days ahead"),
        ("Lead-time WAPE by sales volume", "volume", "Group"),
        ("Lead-time WAPE by category", "category", "Category"),
    ):
        parts += [f"## {title}", _table(
            [column, *names],
            [[label, *(values[name] for name in names)] for label, values in breakdown[key].items()],
        )]
    products = breakdown["products"]
    parts.append(
        f"Per series (mean absolute error): model better for {products['model_better']}, "
        f"worse for {products['model_worse']}. Volume groups that would use the baseline, "
        f"decided on validation: {', '.join(result['fallback_groups']) or 'none'}."
    )

    parts.append("## Inventory simulation")
    parts.append(
        "Stockout days in the data have no simulated demand, so simulated stockouts may be understated."
    )
    measures = ["fill_rate", "stockout_days", "average_inventory", "expired_units", "orders"]
    if source == "STORE" or "expired_value" in result["simulation"][0]["model"]:
        measures += ["average_inventory_value", "expired_value"]
    rows = []
    for case in result["simulation"]:
        for label in ("model", "baseline"):
            rows.append([case["scenario"], label, *(case[label].get(m) for m in measures)])
    parts.append(_table(["Scenario", "Forecast", *measures], rows))
    verdicts = {case["model_better"] for case in result["simulation"]}
    parts.append(
        "The simulation verdict is the same in every scenario: model "
        f"{'better' if True in verdicts else 'not better'}."
        if len(verdicts) == 1
        else "**Inconclusive:** whether the model is better changes between scenarios."
    )
    parts.append("### Assumptions")
    first = result["simulation"][0]["assumptions"]
    parts.append(_table(["Input", "Value", "Source"], [[key, *value] for key, value in first.items()]))

    if "censoring" in result:
        check = result["censoring"]
        parts += [
            "## Treatment of stockout days",
            f"{check['hidden_days']} high-selling days were hidden on purpose and scored against the truth.",
            _table(
                ["Treatment", "B1", "LightGBM (poisson)"],
                [[name, values["B1"], values["poisson"]] for name, values in check["lead_time_wape"].items()],
            ),
            "Filling in is clearly better: " + ("yes." if check["filled_clearly_better"] else "no.")
            + " The pipeline excludes stockout days.",
        ]
    if "against_active" in result:
        parts += ["## Against the active model", _table(
            ["Item", "Value"], [[key, value] for key, value in result["against_active"].items()],
        )]
    parts += [
        "## Limitations",
        "- The forecast target is units sold, which understates demand when stock runs short.",
        "- Excluding sell-out days removes some high-demand days, so forecasts may run low.",
    ]
    if source == "PUBLIC":
        parts += [
            "- The dataset has no stock quantities, batches, expiry dates, costs, lead times, wastage or "
            "returns; the simulation values are assumptions and results are in the dataset's units.",
            "- Its stockout flag covers 06:00 to 22:00 only, unlike the store's definition.",
        ]
    return "\n\n".join(parts) + "\n"
