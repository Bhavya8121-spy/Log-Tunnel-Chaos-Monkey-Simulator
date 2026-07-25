-- reshape.lua
-- Reshapes a Fluent Bit record (raw Kubernetes/Docker log + metadata)
-- into the {service, level, message} object Log Tunnel's /logs/batch endpoint expects.

local function determine_level(message, original_level)
    if original_level ~= nil then
        return string.lower(tostring(original_level))
    end

    local lower_msg = string.lower(message)
    local error_keywords = {"error", "exception", "traceback", "fatal", "panic"}
    
    for _, keyword in ipairs(error_keywords) do
        if string.find(lower_msg, keyword) then
            return "error"
        end
    end

    if string.find(lower_msg, "warn") then
        return "warning"
    end

    return "info"
end

function reshape(tag, timestamp, record)
    local service = "unknown"
    if record.kubernetes ~= nil then
        service = record.kubernetes["container_name"] or service
    end

    local message = record.log or record.message or ""
    -- Docker/Kubernetes tail input leaves a trailing newline on each line.
    message = string.gsub(message, "\n$", "")

    local new_record = {
        service = service,
        level = determine_level(message, record.level),
        message = message
    }

    -- code 2 = replace the record with new_record, keep original timestamp
    return 2, timestamp, new_record
end