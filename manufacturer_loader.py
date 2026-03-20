# manufacturer_loader.py
import yaml
import os
import json

def load_manufacturer_ids(yaml_path="company_identifiers.yaml"):
    """Load Bluetooth manufacturer IDs from YAML into a dict."""
    if not os.path.exists(yaml_path):
        raise FileNotFoundError(f"YAML file not found: {yaml_path}")
    
    with open(yaml_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    company_list = data.get("company_identifiers", [])

    manufacturer_dict = {}
    for item in company_list:
        value = item.get("value")
        name = item.get("name", "Unknown")

        # Handle both string "0x004C" and integer 0x004C
        if isinstance(value, str):
            try:
                value_int = int(value, 16)
            except ValueError:
                continue
        elif isinstance(value, int):
            value_int = value
        else:
            continue

        manufacturer_dict[value_int] = name

    return manufacturer_dict

def load_manufacturer_ids_json(json_path="company_identifiers.json"):
    """Load Bluetooth manufacturer IDs from JSON into a dict."""
    if not os.path.exists(json_path):
        raise FileNotFoundError(f"JSON file not found: {json_path}")

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # Your JSON structure stores entries under "_default"
    entries = data.get("_default", {})

    manufacturer_dict = {}

    for item in entries.values():
        value = item.get("id")
        name = item.get("mfg", "Unknown")

        # Expect hex string like "0x004C"
        if isinstance(value, str):
            try:
                value_int = int(value, 16)
            except ValueError:
                continue
        elif isinstance(value, int):
            value_int = value
        else:
            continue

        manufacturer_dict[value_int] = name

    return manufacturer_dict
