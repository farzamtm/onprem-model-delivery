# Slides

`presentation.md` is a [Marp](https://marp.app/) slide deck. The full write-up behind it is in [`docs/overview.md`](../docs/overview.md).

```bash
# HTML (opens in any browser, speaker notes with "P")
npx @marp-team/marp-cli@latest slides/presentation.md -o slides/presentation.html

# PDF (needs a locally installed Chrome, Chromium or Edge)
npx @marp-team/marp-cli@latest slides/presentation.md --pdf -o slides/presentation.pdf
```

Or open it as a preview in VS Code with the *Marp for VS Code* extension.

The generated files (`*.html`, `*.pdf`) are not committed.
