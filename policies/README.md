Policy files go here. Generate a starter once the shared backend exists:

    attest init --url http://localhost:PORT/mcp --identity admin --identity reader --out policies/default.json

Then edit it so every gateway is tested against the same rules.
