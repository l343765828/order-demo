SELECT created_at
FROM {messages}
WHERE session_id = :session_id AND sequence = :sequence AND role = :role
