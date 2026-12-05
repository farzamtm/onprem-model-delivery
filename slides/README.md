# Folien (Stufe 4)

`presentation.md` ist ein [Marp](https://marp.app/)-Foliensatz. Der ausführliche Text dazu steht in [`docs/task4-presentation.md`](../docs/task4-presentation.md).

```bash
# HTML (öffnet in jedem Browser, Sprechernotizen mit "P")
npx @marp-team/marp-cli@latest slides/presentation.md -o slides/presentation.html

# PDF (braucht einen lokal installierten Chrome, Chromium oder Edge)
npx @marp-team/marp-cli@latest slides/presentation.md --pdf -o slides/presentation.pdf
```

Oder in VS Code mit der Erweiterung *Marp for VS Code* als Vorschau öffnen.

Die erzeugten Dateien (`*.html`, `*.pdf`) werden nicht eingecheckt.
