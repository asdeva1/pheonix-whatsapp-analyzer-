# Run Phoenix with device linking on your own server

Needs Linux with Docker and Docker Compose.

```sh
git clone https://github.com/asdeva1/pheonix-whatsapp-analyzer-.git
cd pheonix-whatsapp-analyzer-/deploy
cp .env.example .env          # fill in CONNECTOR_TOKEN, PHOENIX_HOST, BIND_ADDRESS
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
- Only messages in the consented dates are held, in memory. Only the chats you tick are stored.
- Phoenix sends no messages and no read receipts. The linking library still sends the technical
  acknowledgements any linked device sends.
- Contact and chat names are received from the phone to label chats; only the chosen chats are stored.
- Media files are not downloaded; they appear as placeholders.
- History is partial. WhatsApp decides how much it sends. Message deletions are not recovered.
- The connector needs outbound internet to WhatsApp. Phoenix itself has none.
- Back up the `phoenix-data` volume and encrypt the server's disk: the database is not encrypted.
