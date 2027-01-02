export interface RecordedAudio {
  blob: Blob
  durationMs: number
  mimeType: string
}

export function pickRecorderMimeType(): string | null {
  if (typeof MediaRecorder === 'undefined') return null
  const candidates = [
    'audio/webm;codecs=opus',
    'audio/webm',
    'audio/mp4',
    'audio/ogg;codecs=opus',
  ]
  for (const candidate of candidates) {
    try {
      if (MediaRecorder.isTypeSupported(candidate)) return candidate
    } catch {
      // continue
    }
  }
  return null
}

export class VoiceRecorder {
  private recorder: MediaRecorder | null = null
  private stream: MediaStream | null = null
  private chunks: Blob[] = []
  private startedAt = 0
  private stoppedAt = 0

  get isRecording(): boolean {
    return this.recorder?.state === 'recording'
  }

  async start(): Promise<void> {
    if (this.isRecording) return
    if (
      typeof navigator === 'undefined' ||
      !navigator.mediaDevices?.getUserMedia ||
      typeof MediaRecorder === 'undefined'
    ) {
      throw new Error('media_recorder_unavailable')
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    this.stream = stream
    this.chunks = []
    const mimeType = pickRecorderMimeType()
    const recorder = mimeType
      ? new MediaRecorder(stream, { mimeType })
      : new MediaRecorder(stream)
    this.recorder = recorder
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size > 0) this.chunks.push(event.data)
    }
    recorder.start()
    this.startedAt = Date.now()
    this.stoppedAt = 0
  }

  async stop(): Promise<RecordedAudio | null> {
    const recorder = this.recorder
    const stream = this.stream
    if (!recorder || recorder.state === 'inactive') {
      this.cleanup(stream)
      return null
    }
    const result = new Promise<void>((resolve) => {
      recorder.onstop = () => resolve()
    })
    recorder.stop()
    this.stoppedAt = Date.now()
    await result
    this.cleanup(stream)
    const durationMs = Math.max(0, this.stoppedAt - this.startedAt)
    if (this.chunks.length === 0) return null
    const mimeType = recorder.mimeType || this.chunks[0]?.type || 'audio/webm'
    return {
      blob: new Blob(this.chunks, { type: mimeType }),
      durationMs,
      mimeType,
    }
  }

  cancel(): void {
    const recorder = this.recorder
    const stream = this.stream
    try {
      if (recorder && recorder.state !== 'inactive') recorder.stop()
    } catch {
      // ignore
    }
    this.chunks = []
    this.cleanup(stream)
  }

  private cleanup(stream: MediaStream | null): void {
    if (stream) {
      for (const track of stream.getTracks()) {
        try {
          track.stop()
        } catch {
          // ignore
        }
      }
    }
    this.recorder = null
    this.stream = null
  }
}

export function formatDuration(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor((Number(ms) || 0) / 1000))
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return `${minutes}:${seconds.toString().padStart(2, '0')}`
}
