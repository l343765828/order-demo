SELECT session_id, sequence, stage, detail, confirmation_detail
FROM {follow_ups}
WHERE session_id = :session_id AND sequence = :sequence AND stage IN :stages
