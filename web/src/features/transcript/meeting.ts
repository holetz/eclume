// What the meeting track says about a recording: where the title came from, the names still to decide
// and where a second call begins (contract 2.42.0).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type Schemas } from '../../api/client'
import { unwrap } from '../../api/problem'
import { PEOPLE_KEY } from '../people/queries'
import { recordingKey, transcriptKey } from './queries'

export type Meeting = Schemas['MeetingTrackList']
export type MeetingName = Schemas['MeetingName']

/** Under the recording's key, so deleting the recording drops it too. */
export const meetingKey = (recordingId: string) => [...recordingKey(recordingId), 'meeting'] as const

/**
 * `version` is whatever changes what the meeting says about the recording (its title, its last change and
 * the transcript's revision): a new one reads again, keeping the last answer meanwhile.
 */
export function useMeeting(recordingId: string, version: readonly unknown[] = []) {
  return useQuery({
    queryKey: [...meetingKey(recordingId), ...version],
    queryFn: () =>
      unwrap(
        api.GET('/api/v1/recordings/{recording_id}/meeting-tracks', {
          params: { path: { recording_id: recordingId } },
        }),
      ),
    placeholderData: (previous: Meeting | undefined) => previous,
    refetchOnWindowFocus: true,
  })
}

interface Choice {
  name: MeetingName
  accept: boolean
  personId?: string
}

/** Accepts or refuses a suggested name; whatever is answered, what is stored is read again. */
export function useDecideName(recordingId: string, transcriptId: string) {
  const queryClient = useQueryClient()
  // Read again inside the request, so the buttons stay disabled until the screen shows what is stored.
  const readStored = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: transcriptKey(transcriptId) }),
      queryClient.invalidateQueries({ queryKey: recordingKey(recordingId) }),
      queryClient.invalidateQueries({ queryKey: PEOPLE_KEY }),
    ])
  return useMutation({
    mutationFn: async ({ name, accept, personId }: Choice) => {
      const params = { path: { recording_id: recordingId } }
      const body = { speaker_id: name.speaker_id, name: name.name }
      try {
        return await (accept
          ? unwrap(
              api.POST('/api/v1/recordings/{recording_id}/meeting-names/accept', {
                params,
                body: { ...body, person_id: personId ?? null },
              }),
            )
          : unwrap(api.POST('/api/v1/recordings/{recording_id}/meeting-names/refuse', { params, body })))
      } finally {
        await readStored()
      }
    },
  })
}
