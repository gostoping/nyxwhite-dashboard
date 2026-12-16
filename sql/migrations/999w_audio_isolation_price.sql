-- 12/16 편집용 내보내기: 컷 소리를 대사·효과음으로 나누는 ElevenLabs Voice Isolator 단가(분당 $0.12 = 초당 $0.002)
insert into public.price_book (provider, model, unit, usd, label, source) values
  ('elevenlabs', 'audio-isolation', 'per_second', 0.002, 'ElevenLabs 대사·효과음 나누기(Voice Isolator)', 'ElevenLabs API 가격 2026-12 ($0.12/분)')
on conflict (provider, model, unit) do update set usd = excluded.usd, label = excluded.label, source = excluded.source, updated_at = now();
