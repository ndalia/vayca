import { Redirect } from 'expo-router';

export default function WelcomeScreen() {
  return <Redirect href="/(auth)/sign-in?mode=create" />;
}
