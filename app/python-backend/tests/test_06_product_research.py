
import json
import sys
import urllib.error
import urllib.request

API_URL = "http://127.0.0.1:8000/api/v1/agent-chat/research-test"
PRODUCT_ID = "15394526330985"


def run_test():
    print("\n" + "=" * 60)
    print("TEST 06 - PRODUCT RESEARCH")
    print("=" * 60)
    print(f"Product ID: {PRODUCT_ID}")
    print("Sending research request...\n")

    payload = json.dumps({
        "product_id": PRODUCT_ID
    }).encode("utf-8")

    request = urllib.request.Request(
        API_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            status_code = response.status
            raw_body = response.read().decode("utf-8")

    except urllib.error.HTTPError as error:
        status_code = error.code
        raw_body = error.read().decode("utf-8", errors="replace")

    except Exception as error:
        print("[FAIL] Could not connect to the API.")
        print(f"Reason: {error}")
        return False

    print(f"HTTP Status: {status_code}")
    print("\nCOMPLETE API RESPONSE:")
    print("-" * 60)

    if not raw_body.strip():
        print("[EMPTY RESPONSE]")
        print("The API returned no response body.")
        return False

    try:
        result = json.loads(raw_body)
        print(json.dumps(result, indent=4, ensure_ascii=False))
    except json.JSONDecodeError:
        print(raw_body)
        print("\n[FAIL] Response is not valid JSON.")
        return False

    print("-" * 60)

    if status_code != 200:
        print(f"[FAIL] API returned HTTP {status_code}.")
        return False

    if not isinstance(result, (dict, list)):
        print("[FAIL] Unexpected response format.")
        return False

    print("\n[PASS] Research API returned HTTP 200 with JSON data.")
    print("[INFO] Review the response above for research, evidence and sources.")
    print("[INFO] This test does not approve or apply Shopify changes.")

    return True


if __name__ == "__main__":
    success = run_test()
    sys.exit(0 if success else 1)


#python tests/test_06_product_research.py