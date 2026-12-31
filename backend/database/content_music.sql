CREATE TABLE IF NOT EXISTS public.content_music (
    kind VARCHAR(8) NOT NULL CHECK (kind IN ('post', 'reel', 'moment')),
    content_id BIGINT NOT NULL,
    track_id BIGINT NOT NULL REFERENCES public.music_tracks(id) ON DELETE CASCADE,
    PRIMARY KEY (kind, content_id)
);
ALTER TABLE public.content_music ENABLE ROW LEVEL SECURITY;
