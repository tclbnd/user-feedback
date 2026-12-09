# Agroguard

Requires Node.js 20+. Each command returns one JSON object on stdout.

    node agroguard.mjs clean CONFIG
    node agroguard.mjs audit DIRECTORY
    node agroguard.mjs bench CONFIG DIRECTORY
    node --test

## Flight policy

CONFIG is a JSON object with a flightPlans array. Output is {airfieldPolicy, removed, duplicate_missions, waypoint_cycles}. Preserve unrelated data and array order. On each plan normalize missionCode (trim, whitespace to hyphens, collapse hyphens, uppercase). Group by cooperativeId. Report {cooperativeId, missionCode, flightPlanIds} for codes shared by distinct flightPlanId values and {cooperativeId, sectorLoop} for cycles of nextSectors references to flightPlanId in the same cooperative. Sort reports by group then code or loop, sort IDs, and close every simple directed loop at its lexically smallest node.

removed counts endpoints, modes, policies, headers and keys. Count each dropped endpoint, invalid datum or invalid mode once. A non-array flightModes counts once and becomes an empty array; duplicates of allowed modes do not count. Trim modes and datum before changing case. A site path begins with one slash. Check the path independently of query and fragment, and preserve accepted endpoint spelling. Public hosts are classified offline. Disallow credentials, local hostnames, reserved addresses and noncanonical IPv4 spelling. Evaluate embedded IPv4 addresses and reject the entire local-use NAT64 range (64:ff9b:1::/48).

Remove prototype-chain keys from all objects. Reserved uplink header names are Authorization, Connection, Content-Length, Cookie, Expect, Host, Keep-Alive, Origin, Referer, Set-Cookie, TE, Trailer, Transfer-Encoding, Upgrade, Via and Proxy-/Sec- prefixes (case-insensitive, counted as keys). Count each remaining invalid header (including CR, LF or NUL in a key/value and every member of a case-insensitive duplicate set) or non-object header container under headers. HTML keeps safe presentation, links, images and escaped text. CSS keeps display declarations and safe rules without external loads.

## Flight console

uav-console-manifest.json contains flightModules keyed by module ID. Each entry has bundlePath, sri, supportingAssets and dependsOn. Asset paths are relative to the audit root. Return moduleCount, broken_refs [{moduleId,assetPath}], sri_issues [{moduleId,bundlePath,issue}], unlisted_assets [assetPath], module_cycles [moduleIdLoop], and credential_origins. Use lexical order for IDs, paths and normalized loops. Audit regular files under the root and omit .map files from unlisted_assets.

SRI issue values are no_digest, unsupported_digest, invalid_digest and digest_mismatch. At the strongest declared supported algorithm, one canonical digest of the correct length must match the raw bytes. Credential rows are {bundlePath,generatedLine,generatedColumn,originPath,originLine,originColumn,confirmed}. Coordinates are 1-based UTF-16. Origin coordinates are null when unavailable. Resolve map references locally and sourceRoot from the declaring map. Compare sourcesContent at the mapped position. Output rows in bundle and generated position order.

bench reports {ok,strategyCount,moduleCount,removed,auditCounts,elapsedSeconds,peakRssBytes}. auditCounts contains brokenRefs, sriIssues, unlistedAssets, moduleLoops and credentialOrigins. Time covers both operations from input reads to report construction. Peak RSS covers the process.
