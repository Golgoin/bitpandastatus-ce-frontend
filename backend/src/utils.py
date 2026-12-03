from datetime import datetime, timezone
import re

def convert_to_readable_timestamp(ts):
    """Convert Bitpanda ISO or numeric timestamps to readable UTC strings (dd.mm.yyyy HH:MM UTC+X)."""
    if not ts:
        return None
    try:
        if isinstance(ts, (int, float)):
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        else:
            # Handle ISO format with offset
            dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        
        # Get offset info
        offset = dt.utcoffset()
        offset_hours = int(offset.total_seconds() / 3600) if offset else 0
        
        # Determine UTC label
        if offset_hours == 0:
            tz_label = "UTC"
        else:
            tz_label = f"UTC{'+' if offset_hours > 0 else ''}{offset_hours}"

        return dt.strftime(f'%d.%m.%Y %H:%M {tz_label}')
    except Exception:
        return str(ts)

def clean_text(text):
    """Remove HTML tags or extra whitespace."""
    if not text:
        return ""
    text = re.sub('<[^<]+?>', '', text)
    return text.strip()
