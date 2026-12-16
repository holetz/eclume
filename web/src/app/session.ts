import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { api, StaleSessionError, type Schemas } from '../api/client'
import { ApiError, type Problem } from '../api/problem'
import { clearUserQueries, enterAccount } from './accountScope'

type Me = Schemas['Me']

export const ME_KEY = ['me'] as const

/** The session user, or `null` without a session (401). */
async function fetchMe(): Promise<Me | null> {
  // A read that began under a session that ended since (another account signing in) is made again under the current one.
  const result = await api.GET('/api/v1/me').catch((error: unknown) => {
    if (error instanceof StaleSessionError) return null
    throw error
  })
  if (result === null) return fetchMe()
  const { data, error, response } = result
  if (response.status === 401) return null
  if (!data) throw new ApiError(response.status, (error as Problem | undefined) ?? null)
  return data
}

export function useMe() {
  // Read again each time the tab comes back: another account may have signed in meanwhile, and a screen shown from
  // a fresh cache makes no request that would be refused (#748).
  return useQuery({ queryKey: ME_KEY, queryFn: fetchMe, staleTime: 60_000, refetchOnWindowFocus: 'always' })
}

/** A safe internal path to return to after login; anything else returns to the start. */
export function safeReturnPath(value: string | null): string {
  return value && value.startsWith('/') && !value.startsWith('//') ? value : '/'
}

/**
 * After login or signup: rereads the session and, if the account is not this tab's last one, clears
 * what belonged to the previous one (`accountScope.ts`).
 */
export async function refreshSession(queryClient: QueryClient): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: ME_KEY })
  const me = queryClient.getQueryData<Me | null>(ME_KEY)
  if (me) enterAccount(queryClient, me.user.id, ME_KEY)
}

export function useLogout() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async () => {
      const { response } = await api.POST('/api/v1/auth/logout')
      // An already expired session is also a sign-out.
      if (!response.ok && response.status !== 401) throw new ApiError(response.status, null)
    },
    onSuccess: () => {
      clearUserQueries(queryClient, ME_KEY)
      queryClient.setQueryData(ME_KEY, null)
      navigate('/entrar', { replace: true })
    },
  })
}
