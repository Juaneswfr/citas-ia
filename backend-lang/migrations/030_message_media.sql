-- Archivo de un mensaje del chat (foto, nota de voz, documento), guardado en UPLOADS_DIR/<negocio>/chat/.
-- El media_id de Meta caduca, por eso se guarda al llegar. NULL = mensaje sin archivo o anterior a esta función.
ALTER TABLE messages ADD COLUMN IF NOT EXISTS media_key TEXT, ADD COLUMN IF NOT EXISTS media_type TEXT, ADD COLUMN IF NOT EXISTS media_bytes INTEGER;
