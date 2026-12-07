-- Atomic sliding-window rate limiter

local key = KEYS[1]

local limit = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local request_id = ARGV[3]

-- Use Redis server time so all gateway instances
-- share the same clock.
local time = redis.call("TIME")
local now_ms = (tonumber(time[1]) * 1000)
    + math.floor(tonumber(time[2]) / 1000)

local window_start = now_ms - window_ms

-- 1. Remove requests outside the active window.
redis.call(
    "ZREMRANGEBYSCORE",
    key,
    "-inf",
    window_start
)

-- 2. Count active requests.
local request_count = redis.call("ZCARD", key)

-- 3. Reject if the limit has been reached.
if request_count >= limit then
    local oldest = redis.call(
        "ZRANGE",
        key,
        0,
        0,
        "WITHSCORES"
    )

    local retry_after_ms = 0

    if oldest[2] then
        retry_after_ms = math.max(
            0,
            tonumber(oldest[2]) + window_ms - now_ms
        )
    end

    return {0, request_count, retry_after_ms}
end

-- 4. Record the accepted request.
redis.call(
    "ZADD",
    key,
    now_ms,
    request_id
)

-- 5. Expire the key after the active window.
redis.call("PEXPIRE", key, window_ms)

return {1, request_count + 1, 0}
