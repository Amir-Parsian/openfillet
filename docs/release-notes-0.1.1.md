A bug-fix release. Upgrade if you use 0.1.0: a malformed sketch constraint could close FreeCAD.

## Fixed

- **FreeCAD no longer closes on a malformed sketch constraint.** When the model gave a constraint the wrong
  number of arguments, the whole FreeCAD process ended. Now the model gets an error that lists the accepted
forms and can correct the call.
- **Costs and spending limits work for the default OpenAI and Gemini models.** They had no price, so costs
  showed as unknown and dollar budgets did not apply.
- **Costs count cache writes and long prompts.** OpenAI charges extra for writing to its cache, and some models
  cost more per token when a prompt is very long. Both were left out, so costs could be shown too low.
- Interrupting `openfillet bench` also stops the run under way.

## Added

- `openfillet bench --budget USD` sets a spending limit for a benchmark.

The sketch tools also explain rectangles better to the model, which avoids some failed attempts.

## Upgrade

Run the installer again, or:

```bash
pipx upgrade openfillet
```

With uv: `uv tool upgrade openfillet`. If you installed the FreeCAD add-on, update it in the Addon Manager.

Costs are estimates from [list prices](https://github.com/Amir-Parsian/openfillet/blob/v0.1.1/docs/cost.md#prices)
checked on 2026-12-20. Your provider's bill is what counts.

The [changelog](https://github.com/Amir-Parsian/openfillet/blob/v0.1.1/CHANGELOG.md) has every change. New to
OpenFillet? Start with the [README](https://github.com/Amir-Parsian/openfillet#install-and-start).
