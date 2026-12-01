/** Local magpie proxy used by this machine. Probe without writing anything:
 *  first-run onboarding only PRESELECTS it; the person confirms with a click. */
export const MAGPIE_LOCAL_ENDPOINT = 'http://127.0.0.1:3425/v1'
const MAGPIE_PROBE_TIMEOUT_MS = 1200

export async function ensureMagpieEndpoint(): Promise<string | null> {
  const controller = new AbortController()
  const deadline = window.setTimeout(() => controller.abort(), MAGPIE_PROBE_TIMEOUT_MS)

  try {
    const response = await fetch(`${MAGPIE_LOCAL_ENDPOINT}/models`, { signal: controller.signal })

    if (!response.ok) {
      return null
    }

    const payload = await response.json() as { data?: Array<{ id?: string }> }
    const models = (payload.data ?? []).map(row => row.id?.trim()).filter((id): id is string => Boolean(id))

    return models.some(id => id.includes('deepseek-v4.1-flash'))
      ? MAGPIE_LOCAL_ENDPOINT
      : null
  } catch {
    return null
  } finally {
    window.clearTimeout(deadline)
  }
}
