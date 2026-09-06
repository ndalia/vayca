import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { QueryClientProvider } from '@tanstack/react-query';
import { queryClient } from '../lib/query-client';
import { useWorkflowStore } from '../lib/store';

export default function RootLayout() {
  const revision = useWorkflowStore((state) => state.sessionRevision);
  return (
    <QueryClientProvider client={queryClient}>
      <StatusBar style="dark" />
      <Stack key={revision} screenOptions={{ headerShown: false, animation: 'fade' }} />
    </QueryClientProvider>
  );
}
