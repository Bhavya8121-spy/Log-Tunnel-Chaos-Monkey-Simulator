-- Reshapes a Fluent Bit record (raw Kubernetes/Docker log + metadata)
-- into the {service, level, message} object Log Tunnel's /logs/batch
-- endpoint expects.

function reshape(tag, timestamp, record)
    local service = "unknown"
    if record.kubernetes ~= nil then
        service = record.kubernetes["container_name"] or service
    end

    local message = record.log or record.message or ""
    -- Docker/Kubernetes tail input leaves a trailing newline on each line.
    message = string.gsub(message, "\n$", "")

    local level = "info"
    if record.level ~= nil then
        level = string.lower(tostring(record.level))
    else
        local lower_msg = string.lower(message)
        if string.find(lower_msg, "error") or string.find(lower_msg, "exception")
            or string.find(lower_msg, "traceback") or string.find(lower_msg, "fatal")
            or string.find(lower_msg, "panic") then
            level = "error"
        elseif string.find(lower_msg, "warn") then
            level = "warning"
        end
    end

    local new_record = {
        service = service,
        level = level,
        message = message
    }

    -- code 2 = replace the record with new_record, keep original timestamp
    return 2, timestamp, new_record
end
