import re
import json
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent / ".env"


def read_env():
    if not ENV_FILE.exists():
        raise FileNotFoundError(".env file not found.")

    values = {}

    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")

    return values


def save_token(token):
    content = ENV_FILE.read_text(encoding="utf-8")

    new_line = f"SHOPIFY_ADMIN_ACCESS_TOKEN={token}"
    pattern = r"(?m)^SHOPIFY_ADMIN_ACCESS_TOKEN\s*=.*$"

    if re.search(pattern, content):
        content = re.sub(pattern, lambda _: new_line, content)
    else:
        content = content.rstrip() + "\n" + new_line + "\n"

    ENV_FILE.write_text(content, encoding="utf-8")


def generate_token():
    env = read_env()

    store = env.get("SHOPIFY_STORE_DOMAIN", "").strip()
    client_id = env.get("SHOPIFY_CLIENT_ID", "").strip()
    client_secret = env.get("SHOPIFY_CLIENT_SECRET", "").strip()

    if not all([store, client_id, client_secret]):
        raise ValueError("Check Shopify credentials in your .env file.")

    store = store.replace("https://", "").replace("http://", "").rstrip("/")

    url = f"https://{store}/admin/oauth/access_token"

    data = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode()

    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode())

        token = result.get("access_token")

        if not token:
            raise RuntimeError("Shopify did not return an access token.")

        save_token(token)

        print("\nSUCCESS: SHOPIFY_ADMIN_ACCESS_TOKEN generated and saved.")
        print("Token value hidden for security.")
        print(f"Expires in: {result.get('expires_in')} seconds")
        print(f"Scopes: {result.get('scope', 'Not returned')}")

    except urllib.error.HTTPError as error:
        print(f"\nShopify HTTP error: {error.code}")
        print(error.read().decode(errors="replace"))
        print("Token was not saved.")


if __name__ == "__main__":
    try:
        generate_token()
    except Exception as error:
        print("ERROR:", error)