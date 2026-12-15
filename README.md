# Salieri

Salieri is a voice-first partner for working on musical ideas. You describe what you're
trying to do — a chord progression, a melody, a different feel — and Salieri composes
options you can listen to, compare, and keep developing.

This repository is the **self-hosted edition**: you run it on your own computer, with
your own AI provider account. There is no Salieri server in the middle, and your music,
conversations, and API key stay on your machine.

## Quick start

You will need Docker. On a Mac that can be Docker Desktop or [Colima](#colima-on-macos);
either works. If you use Colima, do that setup first — in particular the one-time
Compose plugin link, without which every `docker compose` command below fails with
`docker: unknown command: docker compose` (the standalone `docker-compose` command
works either way, and the installer detects both).

1. Clone this repository and move into it:

   ```sh
   git clone https://github.com/apellis/salieri.git
   cd salieri
   ```

2. Run the installer:

   ```sh
   scripts/install.sh
   ```

   The first start fetches the instrument sample libraries (about 160 MiB installed), so it
   may take several minutes. By default there is **no password**: Salieri is reachable
   only from this computer. Password options are in the next section.

   The installer only prepares the installation — it does **not** start Salieri.

3. Start Salieri:

   ```sh
   docker compose up -d
   ```

   (On Colima without the Compose plugin linked, that fails with
   `docker: unknown command: docker compose` — use `docker-compose up -d` instead,
   or link the plugin once as shown under [Colima on macOS](#colima-on-macos). The
   installer itself detects either form and prints the right one.)

   First start downloads the samples the installer mentioned. To stop it later:
   `docker compose down` (or `docker-compose down`). To watch it run in the foreground
   instead, drop the `-d` and press Ctrl-C to stop.

4. Open [http://127.0.0.1:8790](http://127.0.0.1:8790).

5. Add your API key by following [the next section](#add-your-api-key).

6. Ask for something musical — for example, “Give me a moody four-chord progression I
   can practise over”. New results play automatically by default. Turn off **Settings →
   Autoplay new results** to wait until you press **Play** or say “play A”.

If any step fails, work through the checks in the
[installation guide](docs/install.md). It also covers installing without Docker,
using a phone on your home Wi-Fi, updating, and common problems.

## Optional: give your installation a password

You don't need one while Salieri is only reachable from your own computer — but be
clear about what that means: without a password, **any** program or user account that
can reach the port on your computer has full access to your sessions, settings and
saved key, and can start billable model turns. If the computer has other user
accounts, or you just prefer a lock, set one. It is required before sharing Salieri
on your home network:

```sh
scripts/install.sh --password 'a password you choose'
```

That's the only installer option. Running it with no arguments installs with no
password (including removing one set earlier). Note: a password on the command line
can remain in your shell history. Only a scrambled hash of it is stored (in the `.env`
file); the password itself is not kept anywhere. Sharing it on your home network
needs a password — see [using Salieri from a phone at home](#using-salieri-from-a-phone-at-home).

## Add your API key

Salieri uses an AI model supplied by a provider you choose. It doesn't include any
model credits, so you need a key from **one** of these providers:

- [OpenAI](https://platform.openai.com/api-keys) — composer **and** voice.
- [Anthropic](https://console.anthropic.com/settings/keys) — composer only; voice is
  unavailable with an Anthropic key.
- An OpenAI-compatible provider — choose **OpenAI-compatible** in Salieri and add its
  base URL as well as its key. Availability of voice depends on that provider.

To put the key in Salieri:

1. Open [http://127.0.0.1:8790](http://127.0.0.1:8790).
2. Select the **Settings** tab — the icon with the sliders, in the sidebar.
3. Choose your provider from the **Provider** menu.
4. Paste your key into the **API key** field. It saves when you leave the field.
5. Choose a model from the **Model** menu. Use the refresh button beside it if the list
   is empty.

The key is stored in your local Salieri data on your computer so you don't have to
paste it each time. Be aware of what that means: it is stored unencrypted in Salieri's
local data folder (in the Docker data volume, if you use Docker), so anyone who can
read that folder — or a backup of it — can recover the key. That is the trade-off for
not pasting it on every visit; protect the computer account and backups accordingly.
Do not paste it into a chat, a terminal transcript, a GitHub issue, or anywhere else.
You can replace or remove it in the same Settings panel.

Your provider will bill your account for the model use. Use a dedicated, revocable
key for Salieri (a separate project key where the provider offers one) and set a
spending limit at the provider, if they offer one. Salieri has its own per-turn and
daily caps, but they are estimates checked before a turn starts — provider-side
limits are the ones that can't be exceeded. Your provider's dashboard is the
authoritative record of cost.

## What leaves your computer

There is no Salieri server, analytics or uploader. But composing means talking to
your chosen AI provider: your messages, recent session context, the names and
contents of pieces the composer needs, and — while personal memory is on (Settings,
on by default) — your saved memory entries are sent to that provider as part of each
request. What the provider retains is governed by your account settings with them.
Voice uses OpenAI directly: microphone audio goes to OpenAI, and enabled memory is
included in the voice assistant's instructions. Turning personal memory off stops
memory being sent; session and piece context still go to the composer.

## Colima on macOS

If you use Colima instead of Docker Desktop, install the Docker tools and start it:

```sh
brew install colima docker docker-compose
mkdir -p ~/.docker/cli-plugins
ln -sfn $(brew --prefix)/opt/docker-compose/bin/docker-compose ~/.docker/cli-plugins/docker-compose
colima start
```

Then run `scripts/install.sh`. More detail is in the
[installation guide](docs/install.md#docker-install-recommended).

## Using Salieri from a phone at home

The default installation is available only on the computer running it. To use it from
a phone on the same home Wi-Fi, follow
[the phone instructions in the installation guide](docs/install.md#phone-on-home-wi-fi-optional).
Please don't forward Salieri's port to the public internet: this edition is designed
for your own computer and home network.

## Project documents

- [Installation guide](docs/install.md) — detailed setup, phone access, updates, and
  troubleshooting.
- [Self-hosted edition plan](docs/self-hosted.md) — what this edition includes and
  leaves out.
- [Hosted edition plan](docs/hosted-plan.md) — the possible future hosted version.
- [Specification](docs/spec.md) — what Salieri is meant to do.
- [Architecture](docs/architecture.md) — how it is put together.

## Sound credits

Instrument samples are downloaded during installation by
[`scripts/fetch_samples.py`](scripts/fetch_samples.py), not stored in this repository:

- Piano, steel and nylon guitar: [Meta Open Sound](https://github.com/facebookincubator/Meta-open-sound) (CC0).
- Bass and electric guitar: Karoryfer Samples, [Growlybass](https://github.com/sfzinstruments/karoryfer.growlybass) and [Black And Green Guitars](https://github.com/sfzinstruments/karoryfer.black-and-green-guitars) (CC0).
- Electric piano: samples from [jRhodes3d](https://github.com/sfzinstruments/jlearman.jRhodes3d) (Jeff Learman, CC BY 4.0).
- Brass, woodwinds, strings, mallets, organs and other sounds: [MuseScore General](https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/) ([MIT license and credits](https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General_License.md)), adapted by S. Christian Collins from FluidR3Mono (Michael Cowgill) and FluidR3 (Frank Wen). The installer keeps the complete license with the sample bank.
