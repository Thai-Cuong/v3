import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiRequest, setAccessToken } from '@/shared/api/httpClient'
import type { components } from '@/api/schema'

export type LoginRequest = components['schemas']['LoginRequest']
export type RegisterRequest = components['schemas']['RegisterRequest']
export type RegisterResponse = components['schemas']['RegisterResponse']
export type VerifyEmailRequest = components['schemas']['VerifyEmailRequest']
export type ResendVerificationRequest = components['schemas']['ResendVerificationRequest']
export type ForgotPasswordRequest = components['schemas']['ForgotPasswordRequest']
export type ResetPasswordRequest = components['schemas']['ResetPasswordRequest']
export type ChangePasswordRequest = components['schemas']['ChangePasswordRequest']
export type AuthTokenResponse = components['schemas']['AuthTokenResponse']
export type MeResponse = components['schemas']['MeResponse']
export type MessageResponse = components['schemas']['MessageResponse']
export type UserProfile = components['schemas']['UserProfile']
export type QuotaSnapshot = components['schemas']['QuotaSnapshot']

export const AUTH_ME_QUERY_KEY = ['auth', 'me'] as const

export function useMeQuery(enabled: boolean) {
  return useQuery<MeResponse>({
    queryKey: AUTH_ME_QUERY_KEY,
    queryFn: () => apiRequest<MeResponse>('/auth/me'),
    enabled,
  })
}

export function useLoginMutation() {
  const qc = useQueryClient()
  return useMutation<AuthTokenResponse, Error, LoginRequest>({
    mutationFn: (payload) =>
      apiRequest<AuthTokenResponse>('/auth/login', {
        method: 'POST',
        body: payload,
        skipAuthRefresh: true,
      }),
    onSuccess: (data) => {
      setAccessToken(data.access_token)
      qc.setQueryData<MeResponse>(AUTH_ME_QUERY_KEY, {
        user: data.user,
        quota: data.quota,
      })
    },
  })
}

export function useRegisterMutation() {
  return useMutation<RegisterResponse, Error, RegisterRequest>({
    mutationFn: (payload) =>
      apiRequest<RegisterResponse>('/auth/register', {
        method: 'POST',
        body: payload,
        skipAuthRefresh: true,
      }),
  })
}

export function useVerifyEmailMutation() {
  return useMutation<MessageResponse, Error, VerifyEmailRequest>({
    mutationFn: (payload) =>
      apiRequest<MessageResponse>('/auth/verify-email', {
        method: 'POST',
        body: payload,
        skipAuthRefresh: true,
      }),
  })
}

export function useResendVerificationMutation() {
  return useMutation<MessageResponse, Error, ResendVerificationRequest>({
    mutationFn: (payload) =>
      apiRequest<MessageResponse>('/auth/resend-verification', {
        method: 'POST',
        body: payload,
        skipAuthRefresh: true,
      }),
  })
}

export function useForgotPasswordMutation() {
  return useMutation<MessageResponse, Error, ForgotPasswordRequest>({
    mutationFn: (payload) =>
      apiRequest<MessageResponse>('/auth/forgot-password', {
        method: 'POST',
        body: payload,
        skipAuthRefresh: true,
      }),
  })
}

export function useResetPasswordMutation() {
  return useMutation<MessageResponse, Error, ResetPasswordRequest>({
    mutationFn: (payload) =>
      apiRequest<MessageResponse>('/auth/reset-password', {
        method: 'POST',
        body: payload,
        skipAuthRefresh: true,
      }),
  })
}

export function useChangePasswordMutation() {
  return useMutation<MessageResponse, Error, ChangePasswordRequest>({
    mutationFn: (payload) =>
      apiRequest<MessageResponse>('/auth/change-password', {
        method: 'POST',
        body: payload,
      }),
  })
}

export function useLogoutMutation() {
  const qc = useQueryClient()
  return useMutation<MessageResponse | undefined, Error, void>({
    mutationFn: async () => {
      try {
        return await apiRequest<MessageResponse>('/auth/logout', {
          method: 'POST',
          skipAuthRefresh: true,
        })
      } catch {
        return undefined
      }
    },
    onSettled: () => {
      setAccessToken('')
      qc.clear()
    },
  })
}
