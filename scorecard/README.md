# scorecard

Two ways to use the same view:

**Standalone.** `index.html` reads `../results/index.json` when served over HTTP.
For a single file with the data baked in (works from `file://`, easy to attach to
a release or a PR):

```
python3 -m runner scorecard      # -> dist/index.html
```

**In a Next.js app.** Copy `ScorecardMatrix.tsx` and `types.ts` into the app, and
pass `results/index.json` as a prop:

```tsx
import ScorecardMatrix from "@/components/ScorecardMatrix";
import data from "@/data/scorecard.json";

export default function Page() {
  return <ScorecardMatrix data={data} />;
}
```

No dependencies and no CSS import: the component styles itself inline, so it
does not touch your Tailwind or CSS-module setup. It expects the `RunRecord`
shape in `types.ts`, which mirrors `schema/results.schema.json`.

The page never invents a number. A run whose status is not `completed`, or whose
harness produced no executed tests, renders as `not run`; a score is computed
only over tests that actually executed.
