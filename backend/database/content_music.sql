CREATE TABLE IF NOT EXISTS public.content_music (
    kind VARCHAR(8) NOT NULL CHECK (kind IN ('post', 'reel', 'moment')),
    content_id BIGINT NOT NULL,
    track_id BIGINT NOT NULL REFERENCES public.music_tracks(id) ON DELETE CASCADE,
    start_seconds INTEGER NOT NULL DEFAULT 0 CHECK (start_seconds >= 0),
    PRIMARY KEY (kind, content_id)
);
ALTER TABLE public.content_music
    ADD COLUMN IF NOT EXISTS start_seconds INTEGER NOT NULL DEFAULT 0 CHECK (start_seconds >= 0);
ALTER TABLE public.content_music ENABLE ROW LEVEL SECURITY;
