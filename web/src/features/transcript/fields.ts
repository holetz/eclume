// The recording's fields (title, tags and the user's fields) with the origin of each value, and the
// mutations to edit and to accept the automatic filling.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { RefObject } from 'react'
import { api, type Schemas } from '../../api/client'
import { unwrap } from '../../api/problem'
import { useLateFailure } from '../../app/lateWrites'
import { fieldsKey, recordingKey, recordingTitle } from './queries'

export type FieldValue = Schemas['RecordingFieldValue']

/** "a, b,, a " → ["a", "b"]: no empty or repeated entries, in the typed order. */
export function parseTags(value: string): string[] {
  return [
    ...new Set(
      value
        .split(',')
        .map((tag) => tag.trim())
        .filter(Boolean),
    ),
  ]
}

/** The built-ins (title and tags) first, then the user's, in list order. */
export function sortFields(items: readonly FieldValue[]): FieldValue[] {
  const rank = (item: FieldValue) => (item.field.builtin === 'title' ? 0 : item.field.builtin === 'tags' ? 1 : 2)
  return [...items].sort((a, b) => rank(a) - rank(b) || a.field.position - b.field.position)
}

export function useRecordingFields(recordingId: string) {
  return useQuery({
    queryKey: fieldsKey(recordingId),
    queryFn: () =>
      unwrap(api.GET('/api/v1/recordings/{recording_id}/fields', { params: { path: { recording_id: recordingId } } })),
  })
}

/**
 * `form` is the field whose form saves here: its saves go out one at a time, in the order they were made, so that an
 * earlier one still in flight when the form was closed and reopened never lands over the last (#746).
 */
export function useFieldMutations(recordingId: string, form?: { fieldId: string; opening: RefObject<number> }) {
  const queryClient = useQueryClient()
  const path = { recording_id: recordingId }
  const store = (values: Schemas['RecordingFieldValues'], touchedBuiltin: boolean) => {
    queryClient.setQueryData(fieldsKey(recordingId), values)
    // Title and tags also live on the recording: re-reads the recording and the library.
    if (touchedBuiltin) {
      void queryClient.invalidateQueries({ queryKey: recordingKey(recordingId), exact: true })
      void queryClient.invalidateQueries({ queryKey: ['recordings'] })
    }
  }

  const late = useLateFailure(() => recordingTitle(queryClient, { recordingId }), form?.opening)
  const put = useMutation({
    ...late,
    scope: form && { id: `recording-field:${recordingId}:${form.fieldId}` },
    mutationFn: ({ field, value }: { field: Schemas['Field']; value: Schemas['FieldValuePut']['value'] }) =>
      unwrap(
        api.PUT('/api/v1/recordings/{recording_id}/fields/{field_id}', {
          params: { path: { ...path, field_id: field.id } },
          body: { value },
        }),
      ),
    onSuccess: (values, { field }) => store(values, field.builtin !== null),
  })
  const accept = useMutation({
    mutationFn: (field: Schemas['Field']) =>
      unwrap(
        api.POST('/api/v1/recordings/{recording_id}/fields/{field_id}/accept', {
          params: { path: { ...path, field_id: field.id } },
        }),
      ),
    onSuccess: (values) => store(values, false),
  })
  const acceptAll = useMutation({
    mutationFn: () => unwrap(api.POST('/api/v1/recordings/{recording_id}/fields/accept', { params: { path } })),
    onSuccess: (values) => store(values, false),
  })
  return { put, accept, acceptAll }
}
