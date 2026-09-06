import { Image } from 'expo-image';
import { router, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { Button } from '../components/Button';
import { Screen } from '../components/Screen';
import { Wordmark } from '../components/Wordmark';
import { apiRequest } from '../lib/api';
import type { TripDraft, TripVisibility } from '@vayca/domain';
import { useWorkflowStore } from '../lib/store';

export default function PublishScreen() {
  const { tripId } = useLocalSearchParams<{ tripId?: string }>();
  const cameraRollPhotos = useWorkflowStore((state) => state.cameraRollPhotos);
  const candidateTrips = useWorkflowStore((state) => state.candidateTrips);
  const selectedCandidateId = useWorkflowStore((state) => state.selectedCandidateId);
  const selectedPhotoAssetIds = useWorkflowStore((state) => state.selectedPhotoAssetIds);
  const togglePhoto = useWorkflowStore((state) => state.togglePhoto);
  const coverMediaAssetId = useWorkflowStore((state) => state.coverMediaAssetId);
  const setSelectedPhotoAssetIds = useWorkflowStore((state) => state.setSelectedPhotoAssetIds);
  const setCoverMediaAssetId = useWorkflowStore((state) => state.setCoverMediaAssetId);
  const setCandidate = useWorkflowStore((state) => state.setCandidate);
  const candidate = candidateTrips.find((item) => item.id === selectedCandidateId);
  const currentCandidateIndex = candidateTrips.findIndex((item) => item.id === selectedCandidateId);
  const nextCandidate =
    candidateTrips.slice(currentCandidateIndex + 1).find((item) => !item.tripId) ??
    candidateTrips.find((item) => !item.tripId);
  const photosForTrip = candidate
    ? cameraRollPhotos.filter((photo) => (candidate.assetIds ?? []).includes(photo.mediaAssetId))
    : cameraRollPhotos;
  const [trip, setTrip] = useState<TripDraft | null>(null);
  const [title, setTitle] = useState('');
  const [summary, setSummary] = useState('');
  const [visibility, setVisibility] = useState<TripVisibility>('public');
  const [publishing, setPublishing] = useState(false);
  const [published, setPublished] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!tripId) {
      setErrorMessage('No trip was selected. Start with a camera-roll scan.');
      return;
    }
    apiRequest<{ trip: TripDraft }>(`/v1/trips/${tripId}`)
      .then(({ trip: result }) => {
        setTrip(result);
        setTitle(result.title);
        setSummary(result.summary);
        if (!selectedPhotoAssetIds.length && result.selectedMediaAssetIds?.length)
          setSelectedPhotoAssetIds(result.selectedMediaAssetIds);
        if (!coverMediaAssetId && result.coverMediaAssetId)
          setCoverMediaAssetId(result.coverMediaAssetId);
      })
      .catch(() => undefined);
  }, [tripId]);

  async function publish() {
    if (!trip) return;
    setErrorMessage(null);
    setPublishing(true);
    try {
      const result = await apiRequest<{ trip: TripDraft }>(`/v1/trips/${trip.id}/publish`, {
        method: 'POST',
        headers: { 'idempotency-key': `publish-${trip.id}-${trip.version}` },
        body: JSON.stringify({
          title,
          summary,
          visibility,
          selectedMediaAssetIds: visibility === 'private' ? selectedPhotoAssetIds : [],
          coverMediaAssetId: visibility === 'private' ? coverMediaAssetId : null,
          tags: (trip.tags ?? []).filter((tag) => tag !== 'draft').slice(0, 5),
        }),
      });
      setTrip(result.trip);
      setPublished(true);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : 'Could not publish this trip.');
    } finally {
      setPublishing(false);
    }
  }

  if (!trip)
    return (
      <Screen contentStyle={styles.content}>
        <Wordmark back />
        <View style={styles.heading}>
          <Text style={styles.eyebrow}>PUBLICATION PREVIEW</Text>
          <Text style={styles.title}>Your trip is not ready yet.</Text>
          <Text style={styles.body}>{errorMessage ?? 'Loading the trip from the server…'}</Text>
        </View>
        <Button label="Back to trips" onPress={() => router.replace('/(tabs)/trips')} />
      </Screen>
    );

  if (published)
    return (
      <Screen contentStyle={styles.content}>
        <Wordmark />
        <View style={styles.success}>
          <Text style={styles.successMark}>↗</Text>
          <Text style={styles.eyebrow}>NOW SHAREABLE</Text>
          <Text style={styles.successTitle}>Your trip has a place to go.</Text>
          <Text style={styles.body}>
            The public view keeps your selected itinerary readable and leaves raw evidence private.
          </Text>
          <Text style={styles.url}>vayca.app/t/{trip.slug ?? 'your-trip'}</Text>
          <Button
            label="Open public trip"
            onPress={() =>
              router.replace({
                pathname: '/trip/[id]',
                params: { id: trip.id, slug: trip.slug ?? '' },
              })
            }
          />
          <Button label="Copy link" kind="outline" onPress={() => undefined} />
          <Button
            label={nextCandidate ? `Start ${nextCandidate.city}` : 'Back to my trips'}
            kind="quiet"
            onPress={() => {
              if (nextCandidate) {
                setCandidate(nextCandidate.id);
                router.replace('/candidates');
              } else {
                router.replace('/(tabs)/trips');
              }
            }}
          />
          {nextCandidate ? (
            <Text style={styles.nextTrip}>Next in your queue · {nextCandidate.country}</Text>
          ) : null}
          <Text style={styles.identity}>
            trip_id · {trip.id}
            {`\n`}owner_user_id · {trip.ownerUserId}
            {`\n`}tenant_id · {trip.tenantId}
          </Text>
        </View>
      </Screen>
    );

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.heading}>
        <Text style={styles.eyebrow}>PUBLICATION PREVIEW</Text>
        <Text style={styles.title}>Choose what the{`\n`}world gets to see.</Text>
        <Text style={styles.body}>
          Sharing is text-only for now. Review the title, summary, dates and places; photos, exact
          coordinates and raw evidence stay private.
        </Text>
      </View>
      <View style={styles.preview}>
        {(() => {
          const coverUri =
            visibility === 'private'
              ? (photosForTrip.find((photo) => photo.mediaAssetId === coverMediaAssetId)?.uri ??
                trip.coverMediaUrl)
              : null;
          return coverUri ? (
            <Image
              source={{ uri: coverUri }}
              style={styles.cover}
              contentFit="cover"
              accessibilityLabel="Trip cover"
            />
          ) : (
            <View style={styles.coverPlaceholder}>
              <Text style={styles.coverMark}>✦</Text>
              <Text style={styles.coverPlaceholderText}>Your chosen photos stay on this phone</Text>
            </View>
          );
        })()}
        <Text style={styles.previewTitle}>{title}</Text>
        <Text style={styles.previewMeta}>
          {trip.city} · {trip.startDate} — {trip.endDate}
        </Text>
        <Text style={styles.previewSummary}>{summary}</Text>
      </View>
      {visibility === 'private' && photosForTrip.length ? (
        <View style={styles.photoPicker}>
          <Text style={styles.label}>ATTACHED PHOTOS · {selectedPhotoAssetIds.length}</Text>
          <Text style={styles.photoHint}>
            Choose a few local photos. They are not uploaded by this beta.
          </Text>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.photoRow}
          >
            {photosForTrip.slice(0, 36).map((photo) => {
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
                        <Text style={styles.coverMark}>✦</Text>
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
      <View style={styles.form}>
        <Text style={styles.label}>TITLE</Text>
        <TextInput value={title} onChangeText={setTitle} style={styles.input} maxLength={120} />
        <Text style={styles.label}>SUMMARY</Text>
        <TextInput
          value={summary}
          onChangeText={setSummary}
          style={[styles.input, styles.textarea]}
          multiline
          maxLength={500}
        />
        <Text style={styles.label}>VISIBILITY</Text>
        <View style={styles.visibility}>
          {(['private', 'unlisted', 'public'] as const).map((item) => (
            <Pressable
              key={item}
              onPress={() => setVisibility(item)}
              style={[styles.visibilityItem, visibility === item && styles.visibilityActive]}
              accessibilityRole="radio"
              accessibilityState={{ checked: visibility === item }}
            >
              <Text
                style={[styles.visibilityText, visibility === item && styles.visibilityTextActive]}
              >
                {item[0]?.toUpperCase()}
                {item.slice(1)}
              </Text>
              <Text style={styles.visibilityHint}>
                {item === 'private'
                  ? 'Only you'
                  : item === 'unlisted'
                    ? 'Anyone with the link'
                    : 'Discoverable'}
              </Text>
            </Pressable>
          ))}
        </View>
      </View>
      <View style={styles.warning}>
        <Text style={styles.warningTitle}>Before you publish</Text>
        <Text style={styles.body}>
          Anyone with a shared link can read the itinerary text. Remove booking numbers, private
          addresses and other sensitive text before publishing. Photos and GPS sketches are not
          shared in this beta.
        </Text>
      </View>
      {errorMessage ? <Text style={styles.error}>{errorMessage}</Text> : null}
      <Button
        label={visibility === 'private' ? 'Save private draft' : 'Publish trip'}
        onPress={publish}
        loading={publishing}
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
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 38, lineHeight: 40 },
  body: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 13 },
  preview: {
    marginHorizontal: 20,
    borderTopWidth: 1,
    borderBottomWidth: 1,
    borderColor: '#D9DED5',
    paddingVertical: 14,
  },
  cover: {
    height: 155,
    width: '100%',
    backgroundColor: '#D9DED5',
    borderRadius: 3,
    marginBottom: 14,
  },
  coverPlaceholder: {
    height: 155,
    width: '100%',
    backgroundColor: '#E0E8DE',
    borderRadius: 3,
    marginBottom: 14,
    alignItems: 'center',
    justifyContent: 'center',
    gap: 6,
  },
  coverMark: { color: '#B7654D', fontSize: 28 },
  coverPlaceholderText: { color: '#6F766D', fontSize: 11 },
  previewTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 25 },
  previewMeta: { color: '#B7654D', fontSize: 11, marginTop: 7 },
  previewSummary: { color: '#6F766D', fontSize: 13, lineHeight: 19, marginTop: 9 },
  nextTrip: { color: '#6F766D', fontSize: 11, textAlign: 'center' },
  form: { paddingHorizontal: 20, gap: 9 },
  label: { color: '#6F766D', fontSize: 10, letterSpacing: 1.2, fontWeight: '700', marginTop: 8 },
  input: {
    color: '#243129',
    fontSize: 16,
    borderBottomWidth: 1,
    borderBottomColor: '#243129',
    minHeight: 44,
    paddingVertical: 8,
  },
  textarea: { minHeight: 74, textAlignVertical: 'top' },
  photoPicker: { gap: 8 },
  photoHint: { color: '#6F766D', fontSize: 12, lineHeight: 17, paddingHorizontal: 20 },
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
  visibility: { gap: 1 },
  visibilityItem: {
    borderBottomWidth: 1,
    borderBottomColor: '#D9DED5',
    paddingVertical: 10,
    flexDirection: 'row',
    justifyContent: 'space-between',
  },
  visibilityActive: { borderBottomColor: '#B7654D' },
  visibilityText: { color: '#6F766D', fontSize: 13 },
  visibilityTextActive: { color: '#243129', fontWeight: '700' },
  visibilityHint: { color: '#9EA69C', fontSize: 11 },
  warning: { marginHorizontal: 20, backgroundColor: '#E8DED0', padding: 15, gap: 2 },
  warningTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 18 },
  error: { color: '#A6554D', fontSize: 12, paddingHorizontal: 20 },
  success: { paddingHorizontal: 20, paddingTop: 40, gap: 16 },
  successMark: { color: '#B7654D', fontSize: 32 },
  successTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 42, lineHeight: 44 },
  url: {
    color: '#B7654D',
    fontFamily: 'monospace',
    fontSize: 12,
    borderTopWidth: 1,
    borderBottomWidth: 1,
    borderColor: '#D9DED5',
    paddingVertical: 14,
  },
  identity: { color: '#9EA69C', fontFamily: 'monospace', fontSize: 10, lineHeight: 17 },
});
