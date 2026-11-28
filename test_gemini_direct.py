
import requests
from backend.config import settings

key = str(settings.gemini_api_key or "").strip()

url = (
    "https://generativelanguage.googleapis.com/"
    "v1beta/models/gemini-embedding-001:embedContent"
)

response = requests.post(
    url,
    headers={
        "x-goog-api-key": key,
        "Content-Type": "application/json",
    },
    json={
        "content": {
            "parts": [
                {"text": "Test Gemini embedding"}
            ]
        },
        "outputDimensionality": 768,
    },
    timeout=30,
)

print("HTTP STATUS:", response.status_code)
print("RESPONSE:", response.text[:1500])

if response.ok:
    print("SUCCESS: API key authentication working")
