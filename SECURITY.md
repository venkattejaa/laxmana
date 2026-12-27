# Security

## Report a problem

Please [open an issue](https://github.com/venkattejaa/laxmana/issues/new) that says only that you found a security
problem, **without the details**. We will then arrange a private way to talk. Never put a key, a pairing code or
personal files in an issue.

Fixes go to `main` and into the next release. Older releases are not fixed, so please check that the problem is still there
in `main`.

## What counts

Laxmana lets an AI model act on your computer, so a web page, a file or a window it reads could try to mislead
it. These must hold even then, and a way around any of them is a security problem:

- An action that needs approval never runs without your yes, and no answer means no.
- A yes is for exactly what was shown, once.
- Another website, another device on your network or a phone you did not pair can't use Laxmana.
- Your keys are kept in the system's password store or an environment variable, never in Laxmana's files, and
  go only to their own provider.

## What does not

- Harm from an action you approved. Laxmana is not a sandbox: a command you approve runs with your rights.
- Someone who can already use your account on the computer.
- Your own tools in `data/tools.json` doing what you wrote in them.
- A model that is wrong or misunderstands you. Read an action before you approve it.
