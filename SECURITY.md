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
- No model and no phone can download a model, start one or install an update. Only your own press on Laxmana's page can. Every download
  is checked against a fixed SHA-256 before it is used.
- The model server inside Laxmana listens only on this computer, and answers only with a key that is new on each start.
- Your keys are kept in the system's password store or an environment variable, never in Laxmana's files, and
  go only to their own provider.

## What does not

- Harm from an action you approved. Laxmana is not a sandbox: a command you approve runs with your rights.
- Someone who can already use your account on the computer.
- Your own tools in `data/tools.json` doing what you wrote in them.
- A model file (`.gguf`) that you got somewhere else and chose yourself. llama.cpp opens it with your rights, so only use files from people
  you trust. Mistakes in llama.cpp itself belong [there](https://github.com/ggml-org/llama.cpp/security), but please tell us too, so that
  we take the fixed version.
- A model that is wrong, misunderstands you, or asks for something bad because a file or page told it to. Small models do that more often.
  Laxmana asks you first, so read an action before you approve it.
