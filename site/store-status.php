<?php
/**
 * Same-origin store catalogue status for one app site.
 *
 * Shared by ivemoved / easy-post / dawnlist / wren .spencerfields.com: the code
 * below the CONFIG block is identical on every site; only CONFIG differs.
 * Edit the copy in each site's repo and deploy with that site's deploy script.
 *
 * Public catalogues only (Apple lookup, Microsoft displaycatalog, the Google
 * Play page) - no store credentials. Returns listed / not listed and the live
 * version. It cannot see "in review" or "in certification".
 *
 * Cache: 12 minutes on disk. If a catalogue does not answer, that store keeps
 * its last good result (marked "stale") instead of showing "could not check".
 */

// ---- CONFIG (per site) -----------------------------------------------------
$SITE_ORIGIN = 'https://easy-post.spencerfields.com';
$CACHE_KEY = 'easypost';
// id: the data-store value on the page's store card.
// type apple: kind 'software' (iPhone/iPad), 'mac-software' (a Mac-only App
// Store app) or 'mac-universal' (a macOS version added to an iPhone/iPad app).
$STORES = [
    ['id' => 'mac', 'name' => 'Mac App Store', 'type' => 'apple', 'appId' => '6797912453', 'kind' => 'mac-software'],
    ['id' => 'microsoft', 'name' => 'Microsoft Store', 'type' => 'microsoft', 'productId' => '9NDSDL5LV5B5'],
    ['id' => 'play', 'name' => 'Google Play (tablets)', 'type' => 'play', 'package' => 'com.spencerfields.easypostfortablets'],
    ['id' => 'companion-ios', 'name' => 'Mobile Companion: App Store', 'type' => 'apple', 'appId' => '6798723985', 'kind' => 'software'],
    ['id' => 'companion-play', 'name' => 'Mobile Companion: Google Play', 'type' => 'play', 'package' => 'com.spencerfields.easypostmobilecompanion'],
];
// ---- END CONFIG -----------------------------------------------------------

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: public, max-age=300');
header('Access-Control-Allow-Origin: ' . $SITE_ORIGIN);
header('Access-Control-Allow-Methods: GET');
header('Vary: Origin');

if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'OPTIONS') {
    http_response_code(204);
    exit;
}

$CACHE_TTL = 720; // seconds
// Keyed to this file's mtime, so a deploy is live at once rather than after
// the cache expires.
$cacheFile = sys_get_temp_dir() . '/' . $CACHE_KEY . '-' . filemtime(__FILE__) . '-store-status.json';

if (is_file($cacheFile) && (time() - filemtime($cacheFile)) < $CACHE_TTL) {
    readfile($cacheFile);
    exit;
}

// Last good result per store, read from the expired cache, for stale-on-error.
$previous = [];
if (is_file($cacheFile)) {
    $old = json_decode((string) @file_get_contents($cacheFile), true);
    foreach (($old['stores'] ?? []) as $row) {
        if (isset($row['id']) && empty($row['error'])) {
            $previous[$row['id']] = $row;
        }
    }
}

function http_get($url, $timeout = 12) {
    $ch = curl_init($url);
    curl_setopt_array($ch, [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_FOLLOWLOCATION => true,
        CURLOPT_TIMEOUT => $timeout,
        CURLOPT_USERAGENT => 'SpencerFieldsSiteStatus/1.0 (+https://software.spencerfields.com/)',
        CURLOPT_HTTPHEADER => ['Accept: application/json, text/html;q=0.9,*/*;q=0.8'],
    ]);
    $body = curl_exec($ch);
    $code = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
    $err = curl_error($ch);
    curl_close($ch);
    return [$code, $body, $err];
}

// Apple's lookup sits behind Akamai, which caches each exact URL for up to
// ~12 hours (Cache-Control: max-age≈43000, X-Cache: TCP_HIT). On 23 Dec 2026
// the UK answer for I've Moved still said 2.0.0 nine hours after 2.1.0 went
// live, while the same URL with any extra parameter said 2.1.0. A token that
// changes every ten minutes keys a fresh edge entry, so a release shows within
// one cache period here. Do not remove it to "tidy" the URL.
function apple_bust() {
    return '&_t=' . intdiv(time(), 600);
}

function apple_lookup($appId, $kind) {
    if ($kind === 'mac-universal') {
        return apple_mac_universal($appId);
    }
    $url = 'https://itunes.apple.com/lookup?id=' . rawurlencode($appId) . '&country=gb' . apple_bust();
    if ($kind === 'mac-software') {
        $url .= '&entity=macSoftware';
    }
    [$code, $body, $err] = http_get($url);
    if ($code !== 200 || !$body) {
        return [false, null, $err ?: ('HTTP ' . $code)];
    }
    $json = json_decode($body, true);
    if (!is_array($json)) {
        return [false, null, 'bad json'];
    }
    foreach (($json['results'] ?? []) as $row) {
        if (($row['kind'] ?? '') === $kind && (string) ($row['trackId'] ?? '') === (string) $appId
            && !empty($row['version'])) {
            return [true, (string) $row['version'], null];
        }
    }
    // Fail closed: no row of the wanted kind => not listed.
    return [false, null, null];
}

// A macOS version added to an iPhone/iPad app shares the app's id. Apple's
// page says "Requires macOS" for the iPad app alone too, because Apple-silicon
// Macs can run it ("Designed for iPad. Not verified for macOS."), so that line
// proves nothing: it showed I've Moved as on the Mac App Store while its macOS
// version was still waiting for review (23 Dec 2026). Listed only on a real
// macOS release: a mac-software row in the lookup, or a page that requires
// macOS and no longer calls the app iPad-only. Otherwise fails closed.
function apple_mac_universal($appId) {
    [$listed, $ver, $err] = apple_lookup($appId, 'mac-software');
    if ($err || $listed) {
        return [$listed, $ver, $err];
    }
    $url = 'https://apps.apple.com/gb/app/id' . rawurlencode($appId) . '?' . ltrim(apple_bust(), '&');
    [$code, $body, $err] = http_get($url, 18);
    if ($code !== 200 || !$body) {
        return [false, null, $err ?: ('HTTP ' . $code)];
    }
    $ipadOnly = stripos($body, 'Not verified for macOS') !== false
        || stripos($body, '"isIOSBinaryMacOSCompatible":true') !== false;
    if ($ipadOnly || stripos($body, 'Requires macOS') === false) {
        return [false, null, null];
    }
    return [true, null, null];
}

function microsoft_lookup($productId) {
    $url = 'https://displaycatalog.mp.microsoft.com/v7.0/products/'
        . rawurlencode($productId) . '?market=GB&languages=en-GB&ms-cv=0';
    [$code, $body, $err] = http_get($url);
    if ($code === 404) {
        return [false, null, null];
    }
    if ($code !== 200 || !$body) {
        return [false, null, $err ?: ('HTTP ' . $code)];
    }
    $json = json_decode($body, true);
    $product = $json['Product'] ?? ($json['Products'][0] ?? null);
    if (!$product) {
        return [false, null, null];
    }
    $lang = strtolower((string) ($product['LocalizedProperties'][0]['Language'] ?? ''));
    // Neutral language means no localised listing copy is live.
    if ($lang === '' || $lang === 'neutral') {
        return [false, null, null];
    }
    foreach (($product['DisplaySkuAvailabilities'] ?? []) as $avail) {
        foreach (($avail['Sku']['Properties']['Packages'] ?? []) as $pkg) {
            $raw = $pkg['Version'] ?? $pkg['PackageVersion'] ?? null;
            if ($raw === null || $raw === '') {
                continue;
            }
            // Packed 64-bit integer: four 16-bit fields.
            $v = (int) $raw;
            $version = ($v >> 48) . '.' . (($v >> 32) & 0xFFFF) . '.' . (($v >> 16) & 0xFFFF);
            if (($v & 0xFFFF) !== 0) {
                $version .= '.' . ($v & 0xFFFF);
            }
            return [true, $version, null];
        }
    }
    // Listed but version unreadable: listed, without inventing a version.
    return [true, null, null];
}

function play_lookup($package) {
    $url = 'https://play.google.com/store/apps/details?id=' . rawurlencode($package) . '&hl=en_GB';
    [$code, $body, $err] = http_get($url, 18);
    if ($code === 404) {
        return [false, null, null];
    }
    if ($code !== 200 || !$body) {
        return [false, null, $err ?: ('HTTP ' . $code)];
    }
    $version = null;
    // Google's page data keeps the version under key "141"; the looser
    // patterns are fallbacks if that key moves.
    if (preg_match('/"141":\[\[\["(\d+(?:\.\d+){1,3})"\]\]/', $body, $m)) {
        $version = $m[1];
    } elseif (preg_match('/\[\[\["(\d+\.\d+(?:\.\d+)?)"\]\]/', $body, $m)) {
        $version = $m[1];
    } elseif (preg_match('/\[\["(\d+\.\d+\.\d+)"\]/', $body, $m)) {
        $version = $m[1];
    }
    return [true, $version, null];
}

$now = gmdate('c');
$out = [];
foreach ($STORES as $s) {
    if ($s['type'] === 'apple') {
        [$listed, $ver, $err] = apple_lookup($s['appId'], $s['kind']);
        $url = 'https://apps.apple.com/app/id' . $s['appId'];
    } elseif ($s['type'] === 'microsoft') {
        [$listed, $ver, $err] = microsoft_lookup($s['productId']);
        $url = 'https://apps.microsoft.com/detail/' . $s['productId'];
    } else {
        [$listed, $ver, $err] = play_lookup($s['package']);
        $url = 'https://play.google.com/store/apps/details?id=' . $s['package'];
    }
    $row = [
        'id' => $s['id'],
        'name' => $s['name'],
        'listed' => (bool) $listed,
        'version' => $ver,
        'url' => $url,
        'checkedAt' => $now,
        'error' => $err,
    ];
    if (!empty($err) && isset($previous[$s['id']])) {
        $row = $previous[$s['id']];
        $row['stale'] = true;
    }
    $out[] = $row;
}

$payload = json_encode(['stores' => $out, 'generatedAt' => $now],
    JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);

// Write then rename, so a reader never sees a half-written cache file.
$tmp = $cacheFile . '.' . getmypid() . '.tmp';
if (@file_put_contents($tmp, $payload) !== false) {
    @rename($tmp, $cacheFile);
}
echo $payload;
