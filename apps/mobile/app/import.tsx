import DateTimePicker, { type DateTimePickerEvent } from '@react-native-community/datetimepicker';
import { router, useLocalSearchParams } from 'expo-router';
import { useEffect, useRef, useState } from 'react';
import { Linking, Modal, Platform, Pressable, StyleSheet, Text, View } from 'react-native';
import { Button } from '../components/Button';
import { Screen } from '../components/Screen';
import { Wordmark } from '../components/Wordmark';
import { getCurrentUser } from '../lib/api';
import { pickPhotoEvidence, scanCameraRoll, type MediaScanOptions } from '../lib/media';
import { useWorkflowStore } from '../lib/store';

export default function ImportScreen() {
  const { scan } = useLocalSearchParams<{ scan?: string }>();
  const account = useWorkflowStore((state) => state.account);
  const setAccount = useWorkflowStore((state) => state.setAccount);
  const setCameraRoll = useWorkflowStore((state) => state.setCameraRoll);
  const [busy, setBusy] = useState(false);
  const [activeAction, setActiveAction] = useState<'scan' | 'manual' | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [startDate, setStartDate] = useState<Date | null>(null);
  const [endDate, setEndDate] = useState<Date | null>(null);
  const [datePicker, setDatePicker] = useState<'start' | 'end' | null>(null);
  const autoStarted = useRef(false);

  function dateInputValue(date: Date | null): string | undefined {
    if (!date) return undefined;
    const pad = (value: number) => String(value).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }

  function readDateRange(): MediaScanOptions {
    return { startDate: dateInputValue(startDate), endDate: dateInputValue(endDate) };
  }

  function dateLabel(date: Date | null): string {
    return date
      ? new Intl.DateTimeFormat(undefined, {
          month: 'short',
          day: 'numeric',
          year: 'numeric',
        }).format(date)
      : 'Choose a date';
  }

  function pickerValue(): Date {
    const selected = (datePicker === 'start' ? startDate : endDate) ?? new Date();
    const minimum = datePicker === 'end' ? startDate : null;
    const maximum = datePicker === 'start' ? endDate : null;
    if (minimum && selected < minimum) return minimum;
    if (maximum && selected > maximum) return maximum;
    return selected;
  }

  function handleDateChange(event: DateTimePickerEvent, date?: Date) {
    if (!datePicker) return;
    if (event.type === 'dismissed') {
      setDatePicker(null);
      return;
    }
    if (datePicker === 'start') setStartDate(date ?? null);
    else setEndDate(date ?? null);
    if (Platform.OS !== 'ios') setDatePicker(null);
  }

  async function currentAccount() {
    const revision = useWorkflowStore.getState().sessionRevision;
    if (account) return account;
    try {
      const user = await getCurrentUser();
      if (revision !== useWorkflowStore.getState().sessionRevision) return null;
      setAccount(user);
      return user;
    } catch {
      router.replace({ pathname: '/(auth)/sign-in', params: { mode: 'create' } });
      return null;
    }
  }

  async function findPastTrip() {
    const revision = useWorkflowStore.getState().sessionRevision;
    const dateRange = readDateRange();
    setBusy(true);
    setActiveAction('scan');
    setErrorMessage(null);
    setStatus('Reading your camera roll…');
    try {
      const user = await currentAccount();
      if (!user || revision !== useWorkflowStore.getState().sessionRevision) return;
      if (Platform.OS === 'web')
        throw new Error('Camera-roll scanning is available in the iPhone app.');
      const result = await scanCameraRoll(
        user.tenantId,
        user.id,
        (count, total) => {
          setStatus(total ? `Read ${count} of ${total} photos…` : `Read ${count} photos…`);
        },
        dateRange,
      );
      if (!setCameraRoll(result.photos, result.candidates, revision)) return;
      if (!result.photos.length) {
        setErrorMessage('No photos were found in that date range.');
        return;
      }
      if (!result.candidates.length) {
        setErrorMessage('No group of three or more photos looked like a trip yet.');
        return;
      }
      setStatus(
        `Scanned ${result.photos.length} photos · ${result.stats.gpsPhotoCount} with GPS · skipped ${result.stats.screenshotsSkipped} screenshots · found ${result.candidates.length} likely trips.`,
      );
      router.push('/candidates');
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : 'Could not read the camera roll.');
    } finally {
      setBusy(false);
      setActiveAction(null);
    }
  }

  async function chooseManually() {
    const revision = useWorkflowStore.getState().sessionRevision;
    const dateRange = readDateRange();
    setBusy(true);
    setActiveAction('manual');
    setErrorMessage(null);
    setStatus('Choose the photos for one trip…');
    try {
      const user = await currentAccount();
      if (!user || revision !== useWorkflowStore.getState().sessionRevision) return;
      const result = await pickPhotoEvidence(user.tenantId, user.id, dateRange);
      if (!result.photos.length) {
        setErrorMessage(
          startDate || endDate
            ? 'No selected photos were in that date range.'
            : 'No photos were selected.',
        );
        return;
      }
      if (!result.candidates.length) {
        setErrorMessage('No trip-sized group was found in those photos.');
        return;
      }
      if (!setCameraRoll(result.photos, result.candidates, revision)) return;
      router.push('/candidates');
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : 'Could not choose photos.');
    } finally {
      setBusy(false);
      setActiveAction(null);
    }
  }

  useEffect(() => {
    if (scan === '1' && !autoStarted.current) {
      autoStarted.current = true;
      void findPastTrip();
    }
  }, [scan]);

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.hero}>
        <Text style={styles.eyebrow}>PHOTO IMPORT</Text>
        <Text style={styles.title}>Start with the{`\n`}trip, not a blank form.</Text>
        <Text style={styles.body}>
          VAYCA reads dates and GPS metadata on your device, groups nearby photos, and gives you a
          short list of likely trips. Full-resolution photos stay on this phone during discovery.
        </Text>
      </View>
      <View style={styles.explainer}>
        <View style={styles.step}>
          <Text style={styles.stepNo}>01</Text>
          <Text style={styles.stepText}>Read the whole accessible camera roll locally.</Text>
        </View>
        <View style={styles.step}>
          <Text style={styles.stepNo}>02</Text>
          <Text style={styles.stepText}>Batch dates and nearby locations into trips and days.</Text>
        </View>
        <View style={styles.step}>
          <Text style={styles.stepNo}>03</Text>
          <Text style={styles.stepText}>You choose the trip and a few photos to attach.</Text>
        </View>
      </View>
      <View style={styles.dateSection}>
        <Text style={styles.dateTitle}>Only scan a time window</Text>
        <Text style={styles.dateBody}>
          Optional. Leave both blank to scan every accessible photo.
        </Text>
        <View style={styles.dateRow}>
          <View style={styles.dateField}>
            <Text style={styles.dateLabel}>FROM</Text>
            <Pressable
              onPress={() => setDatePicker('start')}
              style={styles.dateInput}
              accessibilityRole="button"
              accessibilityLabel={`Scan photos from date: ${dateLabel(startDate)}`}
            >
              <Text style={[styles.dateValue, !startDate && styles.datePlaceholder]}>
                {dateLabel(startDate)}
              </Text>
            </Pressable>
            {startDate ? (
              <Pressable onPress={() => setStartDate(null)} accessibilityRole="button">
                <Text style={styles.clearDate}>Clear</Text>
              </Pressable>
            ) : null}
          </View>
          <View style={styles.dateField}>
            <Text style={styles.dateLabel}>THROUGH</Text>
            <Pressable
              onPress={() => setDatePicker('end')}
              style={styles.dateInput}
              accessibilityRole="button"
              accessibilityLabel={`Scan photos through date: ${dateLabel(endDate)}`}
            >
              <Text style={[styles.dateValue, !endDate && styles.datePlaceholder]}>
                {dateLabel(endDate)}
              </Text>
            </Pressable>
            {endDate ? (
              <Pressable onPress={() => setEndDate(null)} accessibilityRole="button">
                <Text style={styles.clearDate}>Clear</Text>
              </Pressable>
            ) : null}
          </View>
        </View>
        <Text style={styles.dateHint}>Dates use your phone’s local calendar.</Text>
      </View>
      {datePicker && Platform.OS === 'ios' ? (
        <Modal visible transparent animationType="slide" onRequestClose={() => setDatePicker(null)}>
          <View style={styles.modalBackdrop}>
            <View style={styles.calendarCard}>
              <Text style={styles.calendarEyebrow}>PHOTO WINDOW</Text>
              <Text style={styles.calendarTitle}>
                Choose the {datePicker === 'start' ? 'first' : 'last'} day
              </Text>
              <DateTimePicker
                value={pickerValue()}
                mode="date"
                display="inline"
                themeVariant="light"
                accentColor="#9A4D39"
                style={styles.calendar}
                onChange={handleDateChange}
                minimumDate={datePicker === 'end' ? (startDate ?? undefined) : undefined}
                maximumDate={datePicker === 'start' ? (endDate ?? undefined) : undefined}
              />
              <Button label="Done" onPress={() => setDatePicker(null)} />
            </View>
          </View>
        </Modal>
      ) : null}
      {datePicker && Platform.OS === 'android' ? (
        <DateTimePicker
          value={pickerValue()}
          mode="date"
          display="calendar"
          onChange={handleDateChange}
          minimumDate={datePicker === 'end' ? (startDate ?? undefined) : undefined}
          maximumDate={datePicker === 'start' ? (endDate ?? undefined) : undefined}
        />
      ) : null}
      <View style={styles.actions}>
        <Button
          label={'Scan my entire camera roll'}
          onPress={findPastTrip}
          loading={activeAction === 'scan'}
          disabled={busy}
        />
        <Button
          label="Choose photos manually"
          kind="outline"
          onPress={chooseManually}
          loading={activeAction === 'manual'}
          disabled={busy}
        />
      </View>
      {status ? <Text style={styles.status}>{status}</Text> : null}
      {errorMessage ? <Text style={styles.error}>{errorMessage}</Text> : null}
      {errorMessage?.includes('Full Access') ? (
        <View style={styles.settingsAction}>
          <Button
            label="Open photo settings"
            kind="outline"
            onPress={() => void Linking.openSettings()}
          />
        </View>
      ) : null}
      <Text style={styles.note}>
        VAYCA does not silently delete anything. You can remove a photo group or leave a location
        unknown before anything is shared.
      </Text>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 0, gap: 26 },
  hero: { paddingHorizontal: 20, paddingTop: 20 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 10,
    letterSpacing: 1.5,
    fontWeight: '700',
    marginBottom: 13,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 40, lineHeight: 42 },
  body: { color: '#6F766D', fontSize: 15, lineHeight: 22, marginTop: 16 },
  explainer: {
    borderTopWidth: 1,
    borderBottomWidth: 1,
    borderColor: '#D9DED5',
    paddingVertical: 6,
    paddingHorizontal: 20,
  },
  dateSection: {
    marginHorizontal: 20,
    padding: 16,
    borderWidth: 1,
    borderColor: '#D9DED5',
    backgroundColor: '#FCFAF3',
    gap: 8,
  },
  dateTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 20 },
  dateBody: { color: '#6F766D', fontSize: 12, lineHeight: 18 },
  dateRow: { flexDirection: 'row', gap: 10, marginTop: 4 },
  dateField: { flex: 1, gap: 5 },
  dateLabel: { color: '#6F766D', fontSize: 10, fontWeight: '700', letterSpacing: 1.2 },
  dateInput: {
    borderWidth: 1,
    borderColor: '#C8D0C5',
    borderRadius: 4,
    minHeight: 44,
    paddingHorizontal: 10,
    justifyContent: 'center',
  },
  dateValue: { color: '#243129', fontSize: 14 },
  datePlaceholder: { color: '#9EA69C' },
  clearDate: { color: '#B7654D', fontSize: 10, fontWeight: '700', marginTop: 4 },
  dateHint: { color: '#9EA69C', fontSize: 11 },
  modalBackdrop: {
    flex: 1,
    justifyContent: 'flex-end',
    backgroundColor: 'rgba(36,49,41,0.28)',
  },
  calendarCard: {
    backgroundColor: '#FFFFFF',
    borderTopLeftRadius: 22,
    borderTopRightRadius: 22,
    padding: 20,
    gap: 10,
  },
  calendarEyebrow: { color: '#B7654D', fontSize: 10, fontWeight: '700', letterSpacing: 1.4 },
  calendarTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 25, marginBottom: 2 },
  calendar: { backgroundColor: '#FFFFFF' },
  settingsAction: { paddingHorizontal: 20 },
  step: {
    flexDirection: 'row',
    gap: 16,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: '#D9DED5',
  },
  stepNo: { color: '#B9825E', fontSize: 11, fontWeight: '700', width: 24 },
  stepText: { color: '#243129', fontSize: 14, flex: 1 },
  actions: { paddingHorizontal: 20, gap: 6 },
  status: { color: '#B7654D', fontSize: 12, lineHeight: 18, paddingHorizontal: 20 },
  error: { color: '#A6554D', fontSize: 12, lineHeight: 18, paddingHorizontal: 20 },
  note: { color: '#6F766D', fontSize: 12, lineHeight: 18, paddingHorizontal: 20 },
});
