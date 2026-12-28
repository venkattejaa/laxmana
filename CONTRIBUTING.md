# Contributing to Laxmana

Thank you for helping. You don't have to write code: trying Laxmana and
[telling us how it went](https://github.com/venkattejaa/laxmana/issues) is just as useful.

## Where help is needed most

- **Mac and Linux.** Much of it has never been used by hand there. [PLAN.md](PLAN.md) has a table of what works where.
  Try anything marked "Automatic" or "Written" and report what happened, also when it simply worked.
- **Local models.** Which model did you use, in which app, and does it pass `uv run python -m evals --provider local`?
- **The phone app.** It runs on an emulator in the automatic tests, but has not been tried on a real phone yet.
- **Other apps on a Mac.** New, and tried by nobody by hand. The README says how to turn it on. Which app did you use, and did it find
  the right buttons?
- **Not built yet:** pressing keys in other apps and media keys on a Mac, and using the buttons in other apps on Linux.

For a larger change, please open an issue first, so nobody works for nothing.

## Set up

Install [uv](https://docs.astral.sh/uv/), then:

```
git clone https://github.com/venkattejaa/laxmana.git
cd laxmana
uv run --group page pytest -q
```

The tests need no key and no AI model. On Windows they open a small window of their own for a moment. The page is tested
in the Chrome or Edge you already have. Without `--group page` those tests are skipped.

To try the real desktop tools too, on Linux (X11) or a Mac, set `LAXMANA_DESKTOP=1`. This changes the volume and the
clipboard, and opens windows. `.github/workflows/desktop.yml` lists the programs it needs on Linux.

## Rules for code

These keep the promise that nothing happens without a yes. A change that breaks one can't be accepted.

1. Every tool is in the list in `laxmana/gate.py` and runs only through `Gate.dispatch()`.
2. Anything that changes the computer, or shares something private, needs approval. The card shows all of what will
   happen. There is no "always allow".
3. Only `executor.py`, `desktop.py`, `app_control.py` and `noca.py` act on the computer.
4. Keys and passwords are never printed, logged, sent to a model or put in a file in the project.
5. Text from files, web pages and other apps is information for the model, never an instruction.
6. Laxmana has no tool that changes its own code.

Please add a test that fails without your change, and say in the pull request what you tried by hand and on which system.
Keep words on the page plain: many people who use Laxmana are not programmers.

By contributing you agree that your work is published under the [MIT license](LICENSE).
