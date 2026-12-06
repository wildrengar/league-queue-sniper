"""
Centralized Riot API endpoints, platform mappings, and constants.
All endpoints marked as VERIFIED or NOT_VERIFIED based on official documentation.
"""

from enum import Enum
from typing import Final

# ============================================================
# API ENDPOINTS (VERIFIED from official Riot documentation)
# ============================================================

# Account-v1 (Regional routing: americas, europe, asia, sea)
# Source: https://developer.riotgames.com/apis#account-v1
# Verified: 2024 - OpenAPI spec shows /riot/account/v1/accounts/by-riot-id/{gameName}/{tagLine}
ACCOUNT_V1_BASE: Final[str] = "/riot/account/v1"
ACCOUNT_V1_BY_RIOT_ID: Final[str] = f"{ACCOUNT_V1_BASE}/accounts/by-riot-id/{{game_name}}/{{tag_line}}"
ACCOUNT_V1_BY_PUUID: Final[str] = f"{ACCOUNT_V1_BASE}/accounts/by-puuid/{{puuid}}"

# Spectator-v5 (Platform routing: na1, euw1, la1, la2, br1, etc.)
# Source: https://developer.riotgames.com/apis#spectator-v5
# Verified: 2024 - OpenAPI spec shows /lol/spectator/v5/active-games/by-summoner/{encryptedSummonerId}
SPECTATOR_V5_BASE: Final[str] = "/lol/spectator/v5"
SPECTATOR_V5_ACTIVE_GAME: Final[str] = f"{SPECTATOR_V5_BASE}/active-games/by-summoner/{{encrypted_summoner_id}}"
SPECTATOR_V5_FEATURED_GAMES: Final[str] = f"{SPECTATOR_V5_BASE}/featured-games"

# Match-v5 (Regional routing: americas, europe, asia, sea)
# Source: https://developer.riotgames.com/apis#match-v5
# Verified: 2024 - OpenAPI spec shows /lol/match/v5/matches/{matchId}
MATCH_V5_BASE: Final[str] = "/lol/match/v5"
MATCH_V5_MATCH_BY_ID: Final[str] = f"{MATCH_V5_BASE}/matches/{{match_id}}"
MATCH_V5_MATCHES_BY_PUUID: Final[str] = f"{MATCH_V5_BASE}/matches/by-puuid/{{puuid}}/ids"
MATCH_V5_TIMELINE_BY_ID: Final[str] = f"{MATCH_V5_BASE}/matches/{{match_id}}/timeline"

# ============================================================
# PLATFORM TO REGIONAL CLUSTER MAPPING
# ============================================================
# Account-v1 and Match-v5 use regional clusters
# Spectator-v5 uses platform-specific hosts

class Platform(str, Enum):
    """League of Legends platform identifiers."""
    # Americas
    NA1 = "na1"
    BR1 = "br1"
    LA1 = "la1"
    LA2 = "la2"
    OC1 = "oc1"
    # Europe
    EUW1 = "euw1"
    EUN1 = "eun1"
    TR1 = "tr1"
    RU = "ru"
    # Asia
    KR = "kr"
    JP1 = "jp1"
    # SEA
    PH2 = "ph2"
    SG2 = "sg2"
    TH2 = "th2"
    TW2 = "tw2"
    VN2 = "vn2"


class RegionalCluster(str, Enum):
    """Riot API regional clusters for Account-v1 and Match-v5."""
    AMERICAS = "americas"
    EUROPE = "europe"
    ASIA = "asia"
    SEA = "sea"


PLATFORM_TO_CLUSTER: Final[dict[Platform, RegionalCluster]] = {
    # Americas
    Platform.NA1: RegionalCluster.AMERICAS,
    Platform.BR1: RegionalCluster.AMERICAS,
    Platform.LA1: RegionalCluster.AMERICAS,
    Platform.LA2: RegionalCluster.AMERICAS,
    Platform.OC1: RegionalCluster.AMERICAS,
    # Europe
    Platform.EUW1: RegionalCluster.EUROPE,
    Platform.EUN1: RegionalCluster.EUROPE,
    Platform.TR1: RegionalCluster.EUROPE,
    Platform.RU: RegionalCluster.EUROPE,
    # Asia
    Platform.KR: RegionalCluster.ASIA,
    Platform.JP1: RegionalCluster.ASIA,
    # SEA
    Platform.PH2: RegionalCluster.SEA,
    Platform.SG2: RegionalCluster.SEA,
    Platform.TH2: RegionalCluster.SEA,
    Platform.TW2: RegionalCluster.SEA,
    Platform.VN2: RegionalCluster.SEA,
}

CLUSTER_HOSTS: Final[dict[RegionalCluster, str]] = {
    RegionalCluster.AMERICAS: "americas.api.riotgames.com",
    RegionalCluster.EUROPE: "europe.api.riotgames.com",
    RegionalCluster.ASIA: "asia.api.riotgames.com",
    RegionalCluster.SEA: "sea.api.riotgames.com",
}

# Pre-computed lists for template rendering (avoids enum iteration issues)
PLATFORM_VALUES: Final[list[str]] = [p.value for p in Platform]
REGIONAL_CLUSTER_VALUES: Final[list[str]] = [r.value for r in RegionalCluster]

PLATFORM_HOSTS: Final[dict[Platform, str]] = {
    Platform.NA1: "na1.api.riotgames.com",
    Platform.BR1: "br1.api.riotgames.com",
    Platform.LA1: "la1.api.riotgames.com",
    Platform.LA2: "la2.api.riotgames.com",
    Platform.OC1: "oc1.api.riotgames.com",
    Platform.EUW1: "euw1.api.riotgames.com",
    Platform.EUN1: "eun1.api.riotgames.com",
    Platform.TR1: "tr1.api.riotgames.com",
    Platform.RU: "ru.api.riotgames.com",
    Platform.KR: "kr.api.riotgames.com",
    Platform.JP1: "jp1.api.riotgames.com",
    Platform.PH2: "ph2.api.riotgames.com",
    Platform.SG2: "sg2.api.riotgames.com",
    Platform.TH2: "th2.api.riotgames.com",
    Platform.TW2: "tw2.api.riotgames.com",
    Platform.VN2: "vn2.api.riotgames.com",
}

# ============================================================
# RATE LIMIT HEADERS
# ============================================================
RATE_LIMIT_HEADER_APP_LIMIT: Final[str] = "X-App-Rate-Limit"
RATE_LIMIT_HEADER_APP_COUNT: Final[str] = "X-App-Rate-Limit-Count"
RATE_LIMIT_HEADER_METHOD_LIMIT: Final[str] = "X-Method-Rate-Limit"
RATE_LIMIT_HEADER_METHOD_COUNT: Final[str] = "X-Method-Rate-Limit-Count"
RATE_LIMIT_HEADER_RETRY_AFTER: Final[str] = "Retry-After"

# ============================================================
# DEFAULT RATE LIMITS (Personal API Key bootstrap values)
# These are starting values; actual limits are learned from headers.
# ============================================================
DEFAULT_APP_RATE_LIMIT_PER_SEC: Final[int] = 20
DEFAULT_APP_RATE_LIMIT_PER_2MIN: Final[int] = 100

# ============================================================
# PLAYER STATE MACHINE
# ============================================================
class PlayerState(str, Enum):
    UNKNOWN = "UNKNOWN"
    IDLE = "IDLE"
    IN_GAME = "IN_GAME"

# ============================================================
# HTTP HEADERS
# ============================================================
RIOT_TOKEN_HEADER: Final[str] = "X-Riot-Token"
CONTENT_TYPE_JSON: Final[str] = "application/json"

# ============================================================
# TIMEOUTS AND RETRIES
# ============================================================
DEFAULT_REQUEST_TIMEOUT: Final[float] = 5.0
DEFAULT_MAX_RETRIES: Final[int] = 3
DEFAULT_BACKOFF_BASE: Final[float] = 1.0
DEFAULT_BACKOFF_MAX: Final[float] = 30.0

# ============================================================
# SCHEDULER DEFAULTS
# ============================================================
DEFAULT_IDLE_INTERVAL: Final[int] = 45
DEFAULT_IN_GAME_INTERVAL: Final[int] = 8
DEFAULT_EARLY_GAME_INTERVAL: Final[int] = 20
DEFAULT_EARLY_GAME_THRESHOLD: Final[int] = 720  # 12 minutes
DEFAULT_SAFETY_MARGIN: Final[float] = 0.1
DEFAULT_MAX_PLAYERS: Final[int] = 20
DEFAULT_CONFIRM_404: Final[bool] = True
DEFAULT_MATCH_V5_ENRICHMENT: Final[bool] = False