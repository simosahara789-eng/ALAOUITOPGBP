import re
import time
import requests
import pandas as pd
import streamlit as st

REVERB_BASE = "https://api.reverb.com/api"
TIMEOUT = 30

st.set_page_config(page_title="Reverb Bulk Re-List", layout="wide")
st.title("Reverb Link → Bulk Re-List")

token = st.text_input("Reverb Token", type="password")
shipping_profile_id = st.text_input("Shipping Profile ID (UK profile)")
force_gbp = st.checkbox("Force GBP for UK listings", value=True)

delay = st.number_input(
    "Delay between requests (seconds)",
    min_value=0.0,
    max_value=10.0,
    value=0.8,
    step=0.1
)

price_reduction_percentage = st.number_input(
    "Price reduction (%)",
    min_value=0.0,
    max_value=100.0,
    value=20.0,
    step=1.0
)

links_text = st.text_area("Paste Reverb links", height=180)

DEPRECATED_CATEGORY_NAMES = {
    "digital-pianos",
    "midi-controllers",
    "modular-synths",
}

def api_headers(tok: str) -> dict:
    return {
        "Accept": "application/hal+json",
        "Content-Type": "application/hal+json",
        "Accept-Version": "3.0",
        "Authorization": f"Bearer {tok}",
        "User-Agent": "Mozilla/5.0",
    }

def extract_listing_id(url: str) -> str | None:
    patterns = [
        r"/item/(\d+)",
        r"/api/listings/(\d+)",
        r"listings/(\d+)"
    ]
    for pattern in patterns:
        m = re.search(pattern, url)
        if m:
            return m.group(1)
    return None

def apply_discount(price, reduction_percentage: float) -> str:
    try:
        p = float(price)
    except (TypeError, ValueError):
        p = 0.0

    reduction = reduction_percentage / 100.0
    new_price = max(0.0, p * (1.0 - reduction))
    return f"{new_price:.2f}"

def get_listing(tok: str, listing_id: str):
    url = f"{REVERB_BASE}/listings/{listing_id}"
    try:
        r = requests.get(url, headers=api_headers(tok), timeout=TIMEOUT)
        data = r.json() if r.content else {}
        return r.status_code, data
    except requests.RequestException as e:
        return 0, {"error": str(e)}

def get_photo_url(photo_obj: dict) -> str | None:
    if not isinstance(photo_obj, dict):
        return None

    if photo_obj.get("url"):
        return photo_obj["url"]

    links = photo_obj.get("_links", {})
    if isinstance(links, dict):
        if "full" in links and isinstance(links["full"], dict):
            return links["full"].get("href")
        if "large_crop" in links and isinstance(links["large_crop"], dict):
            return links["large_crop"].get("href")
        if "thumbnail" in links and isinstance(links["thumbnail"], dict):
            return links["thumbnail"].get("href")

    return None

def clean_categories(src_categories):
    """
    Remove clearly deprecated category names.
    Keep structure if possible.
    """
    if not src_categories:
        return None

    cleaned = []

    for cat in src_categories:
        if isinstance(cat, str):
            if cat not in DEPRECATED_CATEGORY_NAMES:
                cleaned.append(cat)
        elif isinstance(cat, dict):
            # keep dict categories unless they contain a known deprecated slug/name
            slug = str(cat.get("slug", "")).strip()
            name = str(cat.get("name", "")).strip()
            if slug in DEPRECATED_CATEGORY_NAMES or name in DEPRECATED_CATEGORY_NAMES:
                continue
            cleaned.append(cat)
        else:
            cleaned.append(cat)

    return cleaned or None

def build_payload(src: dict, reduction_percentage: float, ship_profile_id: str, use_gbp: bool):
    title = src.get("title", "").strip()
    description = src.get("description", "").strip()

    price_obj = src.get("price", {}) or {}
    amount = price_obj.get("amount", 0)
    source_currency = price_obj.get("currency", "USD")
    target_currency = "GBP" if use_gbp else source_currency

    new_price = apply_discount(amount, reduction_percentage)

    photos = []
    for p in src.get("photos", []):
        photo_url = get_photo_url(p)
        if photo_url:
            photos.append(photo_url)

    payload = {
        "title": title,
        "description": description,
        "price": {
            "amount": new_price,
            "currency": target_currency
        },
        "photos": photos,
        "quantity": 1
    }

    if ship_profile_id.strip():
        try:
            payload["shipping_profile_id"] = int(ship_profile_id.strip())
        except ValueError:
            payload["shipping_profile_id"] = ship_profile_id.strip()

    # carry over common fields only if present
    for field in ["condition", "make", "model"]:
        if src.get(field):
            payload[field] = src[field]

    cleaned_categories = clean_categories(src.get("categories"))
    if cleaned_categories:
        payload["categories"] = cleaned_categories

    return payload

def create_listing(tok: str, payload: dict):
    url = f"{REVERB_BASE}/listings"
    try:
        r = requests.post(
            url,
            headers=api_headers(tok),
            json=payload,
            timeout=TIMEOUT
        )
        data = r.json() if r.content else {}
        return r.status_code, data
    except requests.RequestException as e:
        return 0, {"error": str(e)}

raw_links = [l.strip() for l in links_text.splitlines() if l.strip()]

parsed = []
for link in raw_links:
    listing_id = extract_listing_id(link)
    parsed.append({
        "link": link,
        "listing_id": listing_id
    })

df = pd.DataFrame(parsed)

st.subheader("Parsed links")
st.dataframe(df, use_container_width=True)

if st.button("Fetch + Re-List"):
    if not token.strip():
        st.error("Please enter your Reverb token.")
        st.stop()

    if df.empty:
        st.error("Please paste at least one Reverb link.")
        st.stop()

    valid = df[df["listing_id"].notna()].copy()

    if valid.empty:
        st.error("No valid Reverb item IDs were found in the links.")
        st.stop()

    results = []
    progress = st.progress(0)
    total = len(valid)

    for i, row in enumerate(valid.to_dict("records"), start=1):
        listing_id = row["listing_id"]

        code_get, src = get_listing(token, listing_id)

        if code_get != 200:
            results.append({
                "source_listing_id": listing_id,
                "fetch_status": code_get,
                "create_status": "",
                "new_listing_id": "",
                "result": "fetch failed",
                "error": src.get("error") or src.get("message") or str(src)
            })
        else:
            payload = build_payload(
                src=src,
                reduction_percentage=price_reduction_percentage,
                ship_profile_id=shipping_profile_id,
                use_gbp=force_gbp
            )

            code_post, created = create_listing(token, payload)

            new_listing_id = created.get("id", "")
            error_msg = (
                created.get("error")
                or created.get("message")
                or created.get("errors")
                or ""
            )

            results.append({
                "source_listing_id": listing_id,
                "fetch_status": code_get,
                "create_status": code_post,
                "new_listing_id": new_listing_id,
                "result": "created" if code_post in (200, 201) else "create failed",
                "error": error_msg
            })

        progress.progress(i / total)
        time.sleep(delay)

    res_df = pd.DataFrame(results)

    st.subheader("Results")
    st.dataframe(res_df, use_container_width=True)

    failed = res_df[res_df["result"] != "created"]
    if not failed.empty:
        st.warning("Some listings failed. Check the 'error' column for the exact API response.")
