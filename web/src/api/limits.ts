// Limits the server enforces on user input, mirrored so a form stops the value before the API
// rejects it. Each constant names the server constant it copies; the generated schema carries no
// constraints, so a change on the server is a change here.

/** `settings_admin.MAX_SPEAKERS`: the speaker counts of a transcription are integers 1..30. */
export const SPEAKERS_MAX = 30

/** `people.ATTRIBUTES`: company, department and job title. */
export const PERSON_ATTRIBUTE_MAX = 120
/** `people.ATTRIBUTES["phone"]`. */
export const PERSON_PHONE_MAX = 40
/** `input_limits.MAX_EMAIL`. */
export const PERSON_EMAIL_MAX = 254
/** `input_limits.MAX_PERSON_NOTES`. */
export const PERSON_NOTES_MAX = 4000
/** `people.MAX_PERSON_TAGS`: tags per person. */
export const PERSON_TAGS_MAX = 20
/** `people.MAX_PERSON_TAG`: characters per person tag. */
export const PERSON_TAG_LENGTH_MAX = 64

/** `agenda_types.Tag` (`extraction.MAX_TAG`): characters per default tag of an agenda type. */
export const TAG_LENGTH_MAX = 64

/** `input_limits.MAX_COLLECTION_NAME`. */
export const COLLECTION_NAME_MAX = 200
/** `input_limits.MAX_COLLECTION_DESCRIPTION`. */
export const COLLECTION_DESCRIPTION_MAX = 2000
