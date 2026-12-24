// Accounts, for an administrator.
import { apiGet, apiPatch, apiPost, type Role } from './client'

// ---- Users (SystemAdministrator only; src/api/routes/admin.py) ----
export type AdminUser = {
  id: string
  email: string
  role: Role
  is_active: boolean
  /** Set while the account is locked after too many wrong passwords; a time in the past means the
   * lock has run out. */
  locked_until: string | null
}

export const listAdminUsers = () => apiGet<AdminUser[]>('/api/v1/admin/users')
export const createAdminUser = (email: string, password: string, role: Role) =>
  apiPost<AdminUser>('/api/v1/admin/users', { email, password, role })
export const changeAdminUserRole = (userId: string, role: Role) =>
  apiPatch<AdminUser>(`/api/v1/admin/users/${userId}/role`, { role })
export const deactivateAdminUser = (userId: string) =>
  apiPost<AdminUser>(`/api/v1/admin/users/${userId}/deactivate`)
export const reactivateAdminUser = (userId: string) =>
  apiPost<AdminUser>(`/api/v1/admin/users/${userId}/reactivate`)
export const unlockAdminUser = (userId: string) =>
  apiPost<AdminUser>(`/api/v1/admin/users/${userId}/unlock`)
export const revokeAdminUserSessions = (userId: string) =>
  apiPost<{ user_id: string; revoked_count: number }>(
    `/api/v1/admin/users/${userId}/revoke-sessions`,
  )
