import { Switch, Route } from "wouter";
import { queryClient } from "./lib/queryClient";
import { QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "@/components/ui/toaster";
import { MobileNav } from "@/components/layout/mobile-nav";
import { useIsMobile } from "@/hooks/use-mobile";

// Pages
import Home from "@/pages/home";
import Itineraries from "@/pages/itineraries";
import CreateItinerary from "@/pages/create-itinerary";
import ItineraryDetail from "@/pages/itinerary/id";
import Explore from "@/pages/explore";
import Community from "@/pages/community";
import Profile from "@/pages/profile";
import NotFound from "@/pages/not-found";

function Router() {
  return (
    <Switch>
      <Route path="/" component={Home} />
      <Route path="/itineraries" component={Itineraries} />
      <Route path="/create-itinerary" component={CreateItinerary} />
      <Route path="/itinerary/:id" component={ItineraryDetail} />
      <Route path="/explore" component={Explore} />
      <Route path="/saved" component={Itineraries} /> {/* Reusing itineraries for saved page for now */}
      <Route path="/community" component={Community} />
      <Route path="/profile" component={Profile} />
      <Route path="/profile/:id" component={Profile} />
      <Route component={NotFound} />
    </Switch>
  );
}

function App() {
  const isMobile = useIsMobile();

  return (
    <QueryClientProvider client={queryClient}>
      <div className={isMobile ? "pb-20" : ""}> {/* Add padding at bottom for mobile nav */}
        <Router />
        {isMobile && <MobileNav />}
        <Toaster />
      </div>
    </QueryClientProvider>
  );
}

export default App;
