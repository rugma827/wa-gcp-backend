"""copy_entries_to_cs.py — Copy all 26 rule/domain/lineage entries into client-monitoring-cs.

Reads every entry (with all aspects) from:
  wealth-advisor-rules    (15 entries)
  wealth-advisor-domain   (7 entries)
  wealth-advisor-lineage  (4 entries)

Creates identical entries inside client-monitoring-cs entry group,
preserving all aspects exactly as-is.

Idempotent — updates if entry already exists.
Run from project root:
  python scripts/copy_entries_to_cs.py
"""

import logging
import os
from pathlib import Path

os.environ.setdefault(
    'GOOGLE_APPLICATION_CREDENTIALS',
    str(Path(__file__).parent.parent / 'agentic-wealthadvisor-9e4f503e15c0.json')
)

from google.cloud import dataplex_v1
from google.cloud.dataplex_v1 import Entry, EntryView, GetEntryRequest, ListEntriesRequest

logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
log = logging.getLogger(__name__)

PROJECT  = 'agentic-wealthadvisor'
LOCATION = 'us-west1'

SOURCE_EGS = [
    'wealth-advisor-rules',
    'wealth-advisor-domain',
    'wealth-advisor-lineage',
]
TARGET_EG = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/client-monitoring-cs'

catalog = dataplex_v1.CatalogServiceClient()


def copy_entry(source_entry: Entry) -> None:
    entry_id = source_entry.name.split('/entries/')[-1]

    # Build new entry — same entry_type and aspects, new name in target EG
    new_entry = Entry(
        entry_type=source_entry.entry_type,
        aspects=dict(source_entry.aspects),
        entry_source=source_entry.entry_source,
    )

    target_name = f'{TARGET_EG}/entries/{entry_id}'

    try:
        catalog.create_entry(parent=TARGET_EG, entry_id=entry_id, entry=new_entry)
        log.info('CREATED  %s', entry_id)
    except Exception as e:
        if 'already exists' in str(e).lower() or 'ALREADY_EXISTS' in str(e):
            try:
                new_entry.name = target_name
                catalog.update_entry(entry=new_entry)
                log.info('UPDATED  %s', entry_id)
            except Exception as e2:
                log.error('UPDATE FAILED %s: %s', entry_id, e2)
        else:
            log.error('CREATE FAILED %s: %s', entry_id, e)


def main() -> None:
    total = 0
    for eg_id in SOURCE_EGS:
        eg_name = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/{eg_id}'
        log.info('=== Reading from %s ===', eg_id)

        stubs = list(catalog.list_entries(
            request=ListEntriesRequest(parent=eg_name, page_size=100)
        ))
        log.info('Found %d entries', len(stubs))

        for stub in stubs:
            # Fetch full entry with all aspects
            full_entry = catalog.get_entry(
                request=GetEntryRequest(name=stub.name, view=EntryView.ALL)
            )
            copy_entry(full_entry)
            total += 1

    log.info('=== Done. %d entries copied to client-monitoring-cs ===', total)

    # Verify — list what's now in client-monitoring-cs
    log.info('=== Verifying client-monitoring-cs contents ===')
    all_entries = list(catalog.list_entries(
        request=ListEntriesRequest(parent=TARGET_EG, page_size=200)
    ))
    bq_count  = sum(1 for e in all_entries if 'assets/bigquery' in e.name)
    doc_count = sum(1 for e in all_entries if 'assets/bigquery' not in e.name)
    log.info('Total entries: %d  (BQ: %d  |  rule/domain/lineage: %d)',
             len(all_entries), bq_count, doc_count)


if __name__ == '__main__':
    main()
