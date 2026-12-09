# Vendored: openalgo-charts 2.7.5 (classic-script builds)

Apache-2.0. Unmodified copies from the npm package `openalgo-charts@2.7.5`,
`dist/*.standalone.js`. See `LICENSE` and `NOTICE`.

Load order matters:

```html
<script src="/vendor/openalgo-charts/openalgo-charts.standalone.js"></script>
<script src="/vendor/openalgo-charts/openalgo-charts.draw.standalone.js"></script>
<script src="/vendor/openalgo-charts/openalgo-charts.indicators.standalone.js"></script>
<script src="/vendor/openalgo-charts/openalgo-charts.widget.standalone.js"></script>
```

Globals: `OpenAlgoCharts`, `OpenAlgoCharts.draw`, `OpenAlgoCharts.widget`.

Data is supplied by `static/chart_pro.js` from the stored Parquet/CSV dataset.
No upstream engine code is edited; upgrades replace these four files.
