-- Nombre del perfil de WhatsApp del cliente (lo que él mismo puso). No pisa customers.name, que escribe el equipo.
ALTER TABLE customers ADD COLUMN IF NOT EXISTS whatsapp_name TEXT;
