import { Image } from 'expo-image';
import { router, useLocalSearchParams } from 'expo-router';
import { useEffect, useMemo, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { Button } from '../components/Button';
import { Confidence } from '../components/Confidence';
import { Screen } from '../components/Screen';
import { TripMapPreview } from '../components/TripMapPreview';
import { Wordmark } from '../components/Wordmark';
import { apiRequest } from '../lib/api';
import type { TripDraft, TripStopCandidate } from '@vayca/domain';
import { useWorkflowStore } from '../lib/store';

export default function ReviewScreen() {
  const { tripId } = useLocalSearchParams<{ tripId?: string }>();
  const cameraRollPhotos = useWorkflowStore((state) => state.cameraRollPhotos);
  const candidateTrips = useWorkflowStore((state) => state.candidateTrips);
  const selectedCandidateId = useWorkflowStore((state) => state.selectedCandidateId);
  const selectedPhotoAssetIds = useWorkflowStore((state) => state.selectedPhotoAssetIds);
  const setSelectedPhotoAssetIds = useWorkflowStore((state) => state.setSelectedPhotoAssetIds);
  const togglePhoto = useWorkflowStore((state) => state.togglePhoto);
  const coverMediaAssetId = useWorkflowStore((state) => state.coverMediaAssetId);
  const setCoverMediaAssetId = useWorkflowStore((state) => state.setCoverMediaAssetId);
  const candidate = candidateTrips.find((item) => item.id === selectedCandidateId);
  const [trip, setTrip] = useState<TripDraft | null>(null);
  const [confirmed, setConfirmed] = useState<string[]>([]);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [savingStopId, setSavingStopId] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;
    if (!tripId) {
      setErrorMessage('No trip was selected. Start with a camera-roll scan.');
      return () => {
        mounted = false;
      };
    }
    apiRequest<{ trip: TripDraft }>(`/v1/trips/${tripId}`)
      .then((result) => {
        if (mounted) {
          setTrip(result.trip);
          if (!selectedPhotoAssetIds.length && result.trip.selectedMediaAssetIds?.length)
            setSelectedPhotoAssetIds(result.trip.selectedMediaAssetIds);
          if (!coverMediaAssetId && result.trip.coverMediaAssetId)
            setCoverMediaAssetId(result.trip.coverMediaAssetId);
        }
      })
      .catch(() => undefined);
    return () => {
      mounted = false;
    };
  }, [tripId]);

  const gaps = useMemo(
    () =>
      (trip?.days ?? []).flatMap((day) =>
        (day.stops ?? []).filter((stop) => stop.needsConfirmation),
      ),
    [trip],
  );
  const remainingGaps = gaps.filter((gap) => !confirmed.includes(gap.id));
  const currentGap = remainingGaps[0];
  const placeCount = (trip?.days ?? []).reduce((total, day) => total + (day.stops ?? []).length, 0);
  const photosForTrip = useMemo(
    () =>
      candidate
        ? cameraRollPhotos.filter((photo) =>
            (candidate.assetIds ?? []).includes(photo.mediaAssetId),
          )
        : [],
    [cameraRollPhotos, candidate],
  );
  const photoChoices = useMemo(() => {
    const representativeIds = new Set(candidate?.representativeAssetIds ?? []);
    return [...photosForTrip]
      .sort(
        (first, second) =>
          Number(representativeIds.has(second.mediaAssetId)) -
          Number(representativeIds.has(first.mediaAssetId)),
      )
      .slice(0, 36);
  }, [candidate, photosForTrip]);

  async function confirmStop(dayId: string, stop: TripStopCandidate) {
    if (!trip) return;
    setErrorMessage(null);
    setSavingStopId(stop.id);
    setConfirmed((current) => [...new Set([...current, stop.id])]);
    setTrip((current) =>
      current
        ? {
            ...current,
            days: (current.days ?? []).map((day) =>
              day.id !== dayId
                ? day
                : {
                    ...day,
                    stops: (day.stops ?? []).map((item) =>
                      item.id === stop.id
                        ? { ...item, needsConfirmation: false, confidenceLevel: 'likely' }
                        : item,
                    ),
                  },
            ),
          }
        : current,
    );
    try {
      await apiRequest(`/v1/trips/${trip.id}/days/${dayId}/stops/${stop.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ needsConfirmation: false }),
      });
    } catch {
      setErrorMessage('This answer is only saved locally. Reconnect before publishing.');
    } finally {
      setSavingStopId(null);
    }
  }

  function chooseSentiment(dayId: string, stopId: string, sentiment: 'loved' | 'liked' | 'skip') {
    if (!trip) return;
    setTrip((current) =>
      current
        ? {
            ...current,
            days: (current.days ?? []).map((day) =>
              day.id !== dayId
                ? day
                : {
                    ...day,
                    stops: (day.stops ?? []).map((stop) =>
                      stop.id === stopId ? { ...stop, sentiment } : stop,
                    ),
                  },
            ),
          }
        : current,
    );
  }

  if (!trip)
    return (
      <Screen contentStyle={styles.content}>
        <Wordmark back />
        <View style={styles.heading}>
          <Text style={styles.eyebrow}>REVIEW YOUR DRAFT</Text>
          <Text style={styles.title}>Your draft is not ready yet.</Text>
          <Text style={styles.body}>{errorMessage ?? 'Loading the trip from the server…'}</Text>
        </View>
        <Button label="Back to trips" onPress={() => router.replace('/(tabs)/trips')} />
      </Screen>
    );

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.heading}>
        <Text style={styles.eyebrow}>REVIEW YOUR DRAFT</Text>
        <Text style={styles.title}>A trip is taking shape.</Text>
        <Text style={styles.body}>
          We found {(trip.days ?? []).length} days, {placeCount} places, and {remainingGaps.length}{' '}
          open {remainingGaps.length === 1 ? 'question' : 'questions'}.
        </Text>
      </View>
      <View style={styles.identity}>
        <Text style={styles.identityText}>trip_id · {trip.id}</Text>
        <Text style={styles.identityText}>owner_user_id · {trip.ownerUserId}</Text>
        <Text style={styles.identityText}>tenant_id · {trip.tenantId}</Text>
      </View>
      {remainingGaps.length ? (
        <View style={styles.gap}>
          <Text style={styles.gapLabel}>ONE THING TO CONFIRM</Text>
          <Text style={styles.gapTitle}>
            {remainingGaps[0]?.uncertaintyReason ?? 'Is this place right?'}
          </Text>
          <Text style={styles.gapBody}>
            You can leave it unknown. VAYCA will never turn uncertainty into false precision.
          </Text>
          <View style={styles.gapActions}>
            <Button
              label="Looks right"
              loading={Boolean(savingStopId)}
              disabled={Boolean(savingStopId)}
              onPress={() => {
                const found = (trip.days ?? [])
                  .flatMap((day) => (day.stops ?? []).map((stop) => ({ day, stop })))
                  .find(({ stop }) => stop.id === currentGap?.id);
                if (found) void confirmStop(found.day.id, found.stop);
              }}
            />
            <Button
              label="Leave unknown"
              kind="quiet"
              disabled={Boolean(savingStopId)}
              onPress={() => {
                const found = (trip.days ?? [])
                  .flatMap((day) => (day.stops ?? []).map((stop) => ({ day, stop })))
                  .find(({ stop }) => stop.id === currentGap?.id);
                if (found) void confirmStop(found.day.id, found.stop);
              }}
            />
          </View>
        </View>
      ) : (
        <View style={styles.ready}>
          <Text style={styles.readyLabel}>REVIEW COMPLETE</Text>
          <Text style={styles.readyTitle}>Everything that needed a human answer has one.</Text>
        </View>
      )}
      {photoChoices.length ? (
        <View style={styles.photoPicker}>
          <Text style={styles.timelineLabel}>CHOOSE A FEW PHOTOS</Text>
          <Text style={styles.photoPickerBody}>
            These are local previews from your selected trip. Tap up to 12 to attach, then choose a
            cover.
          </Text>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.photoRow}
          >
            {photoChoices.map((photo) => {
              const selected = selectedPhotoAssetIds.includes(photo.mediaAssetId);
              return (
                <View key={photo.mediaAssetId} style={styles.photoChoice}>
                  <Pressable
                    onPress={() => togglePhoto(photo.mediaAssetId)}
                    style={[styles.photoButton, selected && styles.photoButtonSelected]}
                    accessibilityRole="checkbox"
                    accessibilityState={{ checked: selected }}
                  >
                    {photo.uri ? (
                      <Image
                        source={{ uri: photo.uri }}
                        style={styles.choiceImage}
                        contentFit="cover"
                      />
                    ) : (
                      <View style={styles.choicePlaceholder}>
                        <Text style={styles.choiceMark}>✦</Text>
                      </View>
                    )}
                    {selected ? <Text style={styles.check}>✓</Text> : null}
                  </Pressable>
                  <Pressable
                    onPress={() => setCoverMediaAssetId(photo.mediaAssetId)}
                    disabled={!selected}
                    style={styles.coverButton}
                  >
                    <Text style={[styles.coverText, !selected && styles.coverTextDisabled]}>
                      {coverMediaAssetId === photo.mediaAssetId ? 'COVER' : 'Make cover'}
                    </Text>
                  </Pressable>
                </View>
              );
            })}
          </ScrollView>
        </View>
      ) : null}
      <View style={styles.timeline}>
        <Text style={styles.timelineLabel}>DAY BY DAY</Text>
        {(trip.days ?? []).map((day) => (
          <View key={day.id} style={styles.day}>
            <View style={styles.dayHead}>
              <Text style={styles.dayNo}>DAY {String(day.dayNumber).padStart(2, '0')}</Text>
              <Text style={styles.dayDate}>{day.localDate}</Text>
            </View>
            <Text style={styles.dayTitle}>{day.title}</Text>
            <Text style={styles.daySummary}>{day.summary}</Text>
            <TripMapPreview points={day.mapPoints} />
            {(day.stops ?? []).map((stop) => (
              <View key={stop.id} style={styles.stop}>
                <View style={styles.time}>
                  <Text style={styles.timeText}>{stop.approximateStartTime ?? '—'}</Text>
                </View>
                <View style={styles.stopContent}>
                  {(cameraRollPhotos.find((photo) =>
                    stop.evidenceMediaAssetIds.includes(photo.mediaAssetId),
                  )?.uri ?? stop.evidenceImageUrl) ? (
                    <Image
                      source={{
                        uri:
                          cameraRollPhotos.find((photo) =>
                            stop.evidenceMediaAssetIds.includes(photo.mediaAssetId),
                          )?.uri ??
                          stop.evidenceImageUrl ??
                          '',
                      }}
                      style={styles.stopImage}
                      contentFit="cover"
                      transition={180}
                      accessibilityLabel={stop.placeName ?? 'Trip evidence'}
                    />
                  ) : null}
                  <Text style={styles.place}>{stop.placeName ?? 'Unknown place'}</Text>
                  <Text style={styles.kind}>{stop.placeType}</Text>
                  <Confidence
                    level={confirmed.includes(stop.id) ? 'likely' : stop.confidenceLevel}
                  />
                  <Text style={styles.evidence}>{stop.evidenceSummary}</Text>
                  {stop.noteSuggestion ? (
                    <Text style={styles.note}>“{stop.noteSuggestion}”</Text>
                  ) : null}
                  <View style={styles.sentiments}>
                    {(['loved', 'liked', 'skip'] as const).map((sentiment) => (
                      <Pressable
                        key={sentiment}
                        onPress={() => chooseSentiment(day.id, stop.id, sentiment)}
                        style={[
                          styles.sentiment,
                          stop.sentiment === sentiment && styles.sentimentActive,
                        ]}
                        accessibilityRole="button"
                      >
                        <Text
                          style={[
                            styles.sentimentText,
                            stop.sentiment === sentiment && styles.sentimentTextActive,
                          ]}
                        >
                          {sentiment === 'loved'
                            ? 'Loved it'
                            : sentiment === 'liked'
                              ? 'Liked it'
                              : 'Would skip'}
                        </Text>
                      </Pressable>
                    ))}
                  </View>
                  <Text style={styles.stopId}>
                    stop_id · {stop.id} · evidence · {stop.evidenceMediaAssetIds[0] ?? 'none'}
                  </Text>
                </View>
              </View>
            ))}
          </View>
        ))}
      </View>
      {errorMessage ? <Text style={styles.error}>{errorMessage}</Text> : null}
      <Button
        label={
          remainingGaps.length
            ? `Confirm ${remainingGaps.length} ${remainingGaps.length === 1 ? 'gap' : 'gaps'}`
            : 'Preview and publish'
        }
        onPress={() =>
          remainingGaps.length
            ? undefined
            : router.push({ pathname: '/publish', params: { tripId: trip.id } })
        }
        disabled={remainingGaps.length > 0}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 0, gap: 24 },
  heading: { paddingHorizontal: 20, paddingTop: 16 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 10,
    letterSpacing: 1.5,
    fontWeight: '700',
    marginBottom: 12,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 40, lineHeight: 42 },
  body: { color: '#6F766D', fontSize: 15, lineHeight: 22, marginTop: 14 },
  identity: {
    marginHorizontal: 20,
    borderTopWidth: 1,
    borderBottomWidth: 1,
    borderColor: '#D9DED5',
    paddingVertical: 10,
    gap: 4,
  },
  identityText: { color: '#9EA69C', fontFamily: 'monospace', fontSize: 9 },
  gap: {
    marginHorizontal: 20,
    backgroundColor: '#E8DED0',
    borderLeftWidth: 3,
    borderLeftColor: '#A6554D',
    padding: 17,
    gap: 10,
  },
  gapLabel: { color: '#A6554D', fontSize: 10, fontWeight: '700', letterSpacing: 1.2 },
  gapTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 22, lineHeight: 25 },
  gapBody: { color: '#6F766D', fontSize: 12, lineHeight: 17 },
  gapActions: { gap: 2, marginTop: 2 },
  ready: {
    marginHorizontal: 20,
    backgroundColor: '#E2E8DD',
    borderLeftWidth: 3,
    borderLeftColor: '#5C6E59',
    padding: 17,
    gap: 8,
  },
  readyLabel: { color: '#5C6E59', fontSize: 10, fontWeight: '700', letterSpacing: 1.2 },
  readyTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 21, lineHeight: 25 },
  photoPicker: { gap: 8 },
  photoPickerBody: { color: '#6F766D', fontSize: 12, lineHeight: 17, paddingHorizontal: 20 },
  photoRow: { gap: 10, paddingHorizontal: 20, paddingTop: 4 },
  photoChoice: { width: 86, gap: 5 },
  photoButton: {
    width: 86,
    height: 86,
    borderRadius: 4,
    overflow: 'hidden',
    backgroundColor: '#D9DED5',
  },
  photoButtonSelected: { borderWidth: 3, borderColor: '#B7654D' },
  choiceImage: { width: '100%', height: '100%' },
  choicePlaceholder: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#E0E8DE',
  },
  choiceMark: { color: '#B7654D', fontSize: 28 },
  check: {
    position: 'absolute',
    right: 5,
    top: 4,
    color: '#FCFAF3',
    fontSize: 14,
    fontWeight: '700',
    backgroundColor: '#B7654D',
    borderRadius: 8,
    width: 16,
    height: 16,
    textAlign: 'center',
    lineHeight: 16,
  },
  coverButton: { minHeight: 20, justifyContent: 'center' },
  coverText: { color: '#B7654D', fontSize: 9, fontWeight: '700', textAlign: 'center' },
  coverTextDisabled: { color: '#B7BFB4' },
  timeline: { gap: 18 },
  timelineLabel: {
    color: '#6F766D',
    fontSize: 10,
    fontWeight: '700',
    letterSpacing: 1.4,
    paddingHorizontal: 20,
  },
  day: {
    borderTopWidth: 1,
    borderTopColor: '#D9DED5',
    paddingTop: 14,
    paddingHorizontal: 20,
    gap: 7,
  },
  dayHead: { flexDirection: 'row', justifyContent: 'space-between' },
  dayNo: { color: '#B9825E', fontSize: 10, fontWeight: '700', letterSpacing: 1.3 },
  dayDate: { color: '#6F766D', fontSize: 11 },
  dayTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 24 },
  daySummary: { color: '#6F766D', fontSize: 13, lineHeight: 18, marginBottom: 7 },
  stop: {
    flexDirection: 'row',
    gap: 14,
    paddingVertical: 11,
    borderTopWidth: 1,
    borderTopColor: '#E1E4DD',
  },
  time: { width: 42, paddingTop: 3 },
  timeText: { color: '#B7654D', fontSize: 11, fontWeight: '700' },
  stopContent: { flex: 1, gap: 5 },
  stopImage: {
    width: '100%',
    height: 118,
    backgroundColor: '#D9DED5',
    borderRadius: 3,
    marginBottom: 4,
  },
  place: { color: '#243129', fontFamily: 'Georgia', fontSize: 20 },
  kind: { color: '#6F766D', textTransform: 'uppercase', letterSpacing: 1.1, fontSize: 9 },
  evidence: { color: '#6F766D', fontSize: 12, lineHeight: 17 },
  note: { color: '#243129', fontFamily: 'Georgia', fontSize: 14, lineHeight: 19 },
  sentiments: { flexDirection: 'row', gap: 6, flexWrap: 'wrap', marginTop: 4 },
  sentiment: {
    borderBottomWidth: 1,
    borderBottomColor: '#D9DED5',
    paddingVertical: 5,
    paddingHorizontal: 2,
  },
  sentimentActive: { borderBottomColor: '#B7654D' },
  sentimentText: { color: '#6F766D', fontSize: 11 },
  sentimentTextActive: { color: '#B7654D', fontWeight: '700' },
  stopId: { color: '#9EA69C', fontFamily: 'monospace', fontSize: 8, marginTop: 3 },
  error: { color: '#A6554D', fontSize: 12, paddingHorizontal: 20 },
});
