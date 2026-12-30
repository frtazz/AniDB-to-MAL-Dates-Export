Synchronize MyAnimeList (MAL) anime watch dates with episode-level viewing dates exported from AniDB, using Animap v2 to establish relationships between anime entries across both databases.

This Python utility fills missing MAL start and finish dates based on watched AniDB episodes while preserving existing dates by default. It supports explicit cross-database mappings, conservative special-episode inference, manual overrides, duplicate episode handling, structural mapping validation, and byte-preserving XML modifications.

Designed for users who maintain their anime collection across MyAnimeList and AniDB and want to synchronize viewing dates without manually editing individual entries or unnecessarily rewriting their original MAL XML export.
Features
- Animap v2 integration — Automatically resolves relationships between MAL and AniDB anime entries using the Animap mapping database.
- Episode-level date synchronization — Derives MAL start and finish dates from recorded AniDB episode viewing dates.
- Existing date preservation — Keeps valid MAL dates unchanged unless overwriting is explicitly requested.
- Selective overwriting — Supports overwriting both dates or only the start or finish date.
- Structural mapping validation — Compares mapped logical episode counts against MAL episode counts before accepting a mapping.
- Special episode inference — Optionally identifies standalone specials when a unique, sufficiently constrained mapping can be established.
- Manual mapping overrides — Allows explicit AniDB anime IDs, episode ranges, episode types, and individual episode IDs to be specified through JSON.
- Duplicate episode handling — Retains the earliest recorded viewing date when multiple AniDB file records represent the same episode.
- Combined episode support — Accounts for mappings where multiple AniDB episodes represent a single logical MAL episode.
- Byte-preserving XML updates — Modifies targeted XML fields without reserializing the entire MAL document, preserving unrelated content and formatting.
- Automatic MAL import flags — Sets <update_on_import>1</update_on_import> on entries whose dates actually change.
- Dry-run mode — Previews proposed date changes without modifying the XML export.
- Separate output file — Generates a new XML document while protecting the original input files.
- CSV reporting — Records mapping attempts, selected episodes, calculated dates, changes, and reasons for skipped entries.
- Detailed debugging — Displays candidate mappings, AniDB episode IDs, viewing dates, validation results, and rejected mapping reasons.
- Automatic Animap downloading — Retrieves the latest Animap release when required.
- No external dependencies — Uses only the Python standard library.
**Requirements**
- Python 3.8 or newer
- MyAnimeList XML export
- AniDB XML export containing episode viewing dates
- Animap v2 JSON mapping database
No third-party Python packages are required.
Basic usage
Preview changes without modifying the XML:
python animap_date_sync.py mal.xml anidb.xml --infer-specials


Generate an updated XML file:
python animap_date_sync.py mal.xml anidb.xml --infer-specials --apply


Test a specific MAL entry with detailed debugging:
python animap_date_sync.py mal.xml anidb.xml --mal-id 49235 --infer-specials --debug


Overwrite existing start and finish dates:
python animap_date_sync.py mal.xml anidb.xml --infer-specials --overwrite --apply


Refresh the Animap database:
python animap_date_sync.py mal.xml anidb.xml --refresh-animap --infer-specials


**How it works**
1. Reads the original MAL XML as bytes to avoid unnecessary document-wide modifications.
2. Extracts watched episode records and viewing dates from the AniDB XML export.
3. Deduplicates episode records using AniDB episode identifiers where available.
4. Loads Animap v2 and builds separate explicit and direct mapping indexes.
5. Applies manual overrides when provided.
6. Evaluates candidate mappings and validates their logical episode counts.
7. Optionally attempts conservative standalone special inference.
8. Calculates start and finish dates from the selected watched episodes.
9. Preserves existing valid MAL dates unless overwriting is enabled.
10. Sets the MAL import flag on entries with actual date changes.
11. Validates the resulting XML before writing a separate output file.
12. Generates a CSV report for reviewing successful and unsuccessful mappings.
Output
**The script generates:**
- An updated MAL XML export when --apply is enabled.
- A CSV report containing mapping decisions, calculated dates, and processing results.
- Console statistics and optional detailed debugging information.
Design philosophy
The script prioritizes conservative mapping and preservation of existing data over forcing a match. Candidate mappings that fail structural validation can be rejected in favor of another candidate or skipped entirely. Special inference is optional, and ambiguous cases can be resolved using manual overrides.
Limitations
- Structural episode-count validation cannot guarantee that a mapping is semantically correct.
- Automatic special inference depends on the available Animap metadata.
- Only recorded AniDB viewing dates can be used.
- Missing or invalid AniDB viewing dates cannot be synchronized.
- The script does not directly modify an online MAL or AniDB account.
- Updated XML should be reviewed before importing.
Data sources
- Animap — Cross-database anime mapping.
- AniDB — Episode-level anime viewing information.
- MyAnimeList — Target anime collection and XML export format.
