# Run Phoenix with device linking on your own server

Needs Linux with Docker and Docker Compose.

```sh
git clone https://github.com/asdeva1/pheonix-whatsapp-analyzer-.git
cd pheonix-whatsapp-analyzer-/deploy
cp .env.example .env          # fill in CONNECTOR_TOKEN, PHOENIX_HOST, BIND_ADDRESS
docker compose run --rm model-pull     # downloads the AI model once, several GB
docker compose up -d --build
docker compose exec phoenix python -m app.cli create-user YOURNAME
```

Open `https://PHOENIX_HOST`. The certificate is signed by the server's own authority, so browsers
warn until you install that authority's root certificate on the examiners' computers.

## Before using it on anyone's phone

- WhatsApp does not allow unofficial linked clients and may restrict or ban the number.
  Get legal sign-off, and tell the holder.
- Test first with a spare number of your own.
- Check on the phone afterwards that the device is gone (WhatsApp, Linked devices).
  If the server stops during a session, Phoenix cannot remove it for you.

## What it does and does not do

- The number that scans must match the number on the case, or it is unlinked and nothing is kept.
- Only messages in the consented dates are held, in memory. All chats are copied except the ones
  excluded on the link screen; excluded chats are not stored.
- Phoenix sends no messages and no read receipts. The linking library still sends the technical
  acknowledgements any linked device sends.
- Contact and chat names are received from the phone to label chats.
- Photos, voice notes, videos and documents are copied with a SHA-256 each, up to 16 MB a file and
  500 MB a case, where WhatsApp still has them. Missing files are marked. They are stored in the
  database, so backups grow. Voice notes are not transcribed.
- History is partial. WhatsApp decides how much it sends. Message deletions are not recovered.
- The connector needs outbound internet to WhatsApp. Phoenix itself has none.
- Back up the `phoenix-data` volume and encrypt the server's disk: the database is not encrypted.

## AI analysis

**Quick** mode asks the model for search words (English, Telugu and Hindi, in both scripts) and reads
only the matching messages and those around them. **Full** mode reads every message. Quick can miss
things that use other words. Statements that do not cite a real message are discarded; an examiner
confirms or rejects the rest. It is an aid to reading the evidence, not evidence.

**Watch triggers** flag words such as money, secrecy and account numbers without any model.

**Local model** (Ollama): runs on the server with no internet access. Small models are weak at Telugu,
above all Telugu typed in English letters. A 7B model needs about 8 GB of memory free for Docker;
set `AI_MODEL` in `deploy/.env` to change it.

## Using Claude (optional)

Claude is Anthropic's hosted model. It also looks at copied photos and PDFs. It cannot listen to
voice notes. Claude Haiku 5.5 reads the messages (low cost) and Claude Sonnet 5.6 writes the report analysis;
change them with `CLAUDE_READ_MODEL` and `CLAUDE_MODEL` in `deploy/.env`. Phoenix shows an estimated cost
before anything is read. What you analyse with it **leaves your server**, and it is charged to your API account.
Its accuracy on your data has not been tested: check findings against the messages.

1. Create an API key at https://console.anthropic.com and set a spend limit there.
2. Put it in `deploy/.env` as `ANTHROPIC_API_KEY=`. Do not share or commit it.
3. From `deploy`: `docker compose -f docker-compose.yml -f claude.yml up -d --build`
4. On each case, under **Case and consent**, record that the signed consent covers sending content to
   Anthropic. Without that, Claude is not offered for the case.

To go back, run `docker compose up -d` without `claude.yml`.

## Forgotten password
From the `deploy` folder:

    docker compose exec phoenix python -m app.cli list-users
    docker compose exec phoenix python -m app.cli reset-password NAME
