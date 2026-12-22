import re

from obitrain.fit_import import FitSource

# Only COROS's EU FIT storage; other regions are added once their host is seen
COROS = FitSource(
    name='COROS',
    storage='https://s3eu.coros.com',
    link=re.compile(r'https://s3eu\.coros\.com/fit/v2/\d+/(?P<file>[A-Za-z0-9_.-]+\.fit)'),
    link_format='https://s3eu.coros.com/fit/v2/…/….fit',
    name_md5_tail=re.compile(r'_(?P<tail>[0-9a-f]{10})\.fit$'),
)

COROS_GUIDE = """\
COROS: links come from the COROS MCP. Its rules: export only when the user explicitly asks, only the range they
named; never poll, schedule or resume later on your own. COROS allows 50 FIT files per user per day and counts a
file when it hands out the link. Recipe:
1. List the COROS activities for the range (querySportRecords) and the Obitrain sessions for the same
   dates (api_get /v1/training/sessions with from_date/to_date).
2. Skip an activity when an Obitrain session whose source is not `healthconnect` starts within
   2 minutes of it; one only from Health Connect still gets imported, Obitrain merges the copies.
3. Ask COROS for links only for the rest (queryActivityFitFileDownloadUrls, ≤10 per call), then call
   this tool with those links and a name per link.
4. Report imported, already there, failed and what's left for another day.
"""
