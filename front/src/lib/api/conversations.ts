// T019 — Módulo de API de clientes, conversaciones y mensajes

import { apiFetch } from './client';
import type { CustomerSummary } from '../types/customer-summary';
import type { CustomerCreate, CustomerOut, CustomerUpdate, ConversationHit, ConversationOut, MessageOut } from '../types/api';

// ── Customers ─────────────────────────────────────────────────────────────────

/** POST /workspaces/{workspaceId}/customers — crea cliente (phone + name requeridos) */
export async function createCustomer(workspaceId: string, body: CustomerCreate): Promise<CustomerOut> {
  return apiFetch<CustomerOut>(`/workspaces/${workspaceId}/customers`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

/** GET /workspaces/{workspaceId}/customers */
export async function listCustomers(workspaceId: string): Promise<CustomerOut[]> {
  return apiFetch<CustomerOut[]>(`/workspaces/${workspaceId}/customers`);
}

/** GET /workspaces/{workspaceId}/customers/{customerId} */
export async function getCustomer(workspaceId: string, customerId: string): Promise<CustomerOut> {
  return apiFetch<CustomerOut>(`/workspaces/${workspaceId}/customers/${customerId}`);
}

/** GET /workspaces/{workspaceId}/customers/{customerId}/summary — citas, estadísticas y pagos (pagos solo manager+) */
export async function getCustomerSummary(workspaceId: string, customerId: string): Promise<CustomerSummary> {
  return apiFetch<CustomerSummary>(`/workspaces/${workspaceId}/customers/${customerId}/summary`);
}

/** PATCH /workspaces/{workspaceId}/customers/{customerId} */
export async function updateCustomer(
  workspaceId: string,
  customerId: string,
  body: CustomerUpdate,
): Promise<CustomerOut> {
  return apiFetch<CustomerOut>(`/workspaces/${workspaceId}/customers/${customerId}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
}

// ── Conversations ─────────────────────────────────────────────────────────────

/** GET /workspaces/{workspaceId}/conversations */
export async function listConversations(
  workspaceId: string,
  status?: string,
): Promise<ConversationOut[]> {
  const qs = status ? `?status=${status}` : '';
  return apiFetch<ConversationOut[]>(`/workspaces/${workspaceId}/conversations${qs}`);
}

/** GET /workspaces/{workspaceId}/conversations/{conversationId} */
export async function getConversation(
  workspaceId: string,
  conversationId: string,
): Promise<ConversationOut> {
  return apiFetch<ConversationOut>(`/workspaces/${workspaceId}/conversations/${conversationId}`);
}

/** GET /workspaces/{workspaceId}/conversations/{conversationId}/messages */
export async function listMessages(
  workspaceId: string,
  conversationId: string,
): Promise<MessageOut[]> {
  return apiFetch<MessageOut[]>(
    `/workspaces/${workspaceId}/conversations/${conversationId}/messages`,
  );
}

/** POST /workspaces/{workspaceId}/conversations/{conversationId}/messages — responde al cliente (409 si la ventana de 24 h está cerrada) */
export async function sendMessage(
  workspaceId: string,
  conversationId: string,
  text: string,
): Promise<MessageOut> {
  return apiFetch<MessageOut>(
    `/workspaces/${workspaceId}/conversations/${conversationId}/messages`,
    { method: 'POST', body: JSON.stringify({ text }) },
  );
}

/** GET /workspaces/{workspaceId}/conversations/search — por cliente (nombre, teléfono) o por texto de un mensaje */
export async function searchConversations(workspaceId: string, q: string): Promise<ConversationHit[]> {
  return apiFetch<ConversationHit[]>(
    `/workspaces/${workspaceId}/conversations/search?q=${encodeURIComponent(q)}`,
  );
}
