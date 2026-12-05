import json
from pathlib import Path
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

def main():
    secrets_path = Path("client_secrets.json")
    if not secrets_path.exists():
        raise FileNotFoundError("Place client_secrets.json in this folder first.")

    flow = InstalledAppFlow.from_client_secrets_file(str(secrets_path), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")

    token_path = Path("yt_token.json")
    token_path.write_text(creds.to_json(), encoding="utf-8")
    print("Saved yt_token.json successfully.")

if __name__ == "__main__":
    main()
