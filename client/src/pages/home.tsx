import { useState, useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useIsMobile } from "@/hooks/use-mobile";
import { Navbar } from "@/components/layout/navbar";
import { ItineraryPost } from "@/components/itinerary/itinerary-post";
import { Skeleton } from "@/components/ui/skeleton";
import { ScrollArea, ScrollBar } from "@/components/ui/scroll-area";
import { sampleItineraries, sampleUsers } from "@/lib/sample-data";
import { SearchIcon, PlusCircle } from "lucide-react";

export default function Home() {
  const isMobile = useIsMobile();
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [selectedCategory, setSelectedCategory] = useState<string>("All");

  // Mock user for development
  const user = {
    id: 1,
    name: "Sarah Thompson",
    email: "sarah@example.com",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  };

  const { data: itineraries, isLoading: isLoadingItineraries } = useQuery({
    queryKey: ['/api/itineraries'],
    enabled: false, // Disable real API call for now
  });
  
  const categories = ["All", "Beach", "Mountains", "City", "Historic", "Food", "Adventure", "Budget", "Luxury"];

  // Simulate pull-to-refresh functionality
  useEffect(() => {
    if (isRefreshing) {
      const timer = setTimeout(() => {
        setIsRefreshing(false);
      }, 1500);
      return () => clearTimeout(timer);
    }
  }, [isRefreshing]);

  return (
    <div className="min-h-screen flex flex-col">
      {/* Mobile-specific header with app name */}
      <header className="sticky top-0 z-50 bg-white border-b border-gray-200 sm:hidden">
        <div className="flex items-center justify-between p-4">
          <h1 className="text-2xl font-bold font-serif bg-gradient-to-r from-primary to-purple-500 text-transparent bg-clip-text">
            Vayca
          </h1>
          <div className="flex items-center space-x-4">
            <button className="text-gray-600">
              <SearchIcon className="h-6 w-6" />
            </button>
            <button className="text-gray-600">
              <PlusCircle className="h-6 w-6" />
            </button>
          </div>
        </div>
      </header>

      {/* Desktop navbar */}
      {!isMobile && <Navbar user={user} />}

      {/* Itinerary categories filter */}
      <div className="bg-white border-b border-gray-200 py-4 px-4">
        <ScrollArea className="w-full whitespace-nowrap">
          <div className="flex space-x-3">
            {categories.map((category) => (
              <div key={category} className="flex-shrink-0">
                <button 
                  onClick={() => setSelectedCategory(category)}
                  className={`px-4 py-2 rounded-full text-sm font-medium transition ${
                    selectedCategory === category 
                      ? "bg-primary text-white" 
                      : "bg-gray-100 hover:bg-gray-200"
                  }`}
                >
                  {category}
                </button>
              </div>
            ))}
          </div>
          <ScrollBar orientation="horizontal" />
        </ScrollArea>
      </div>

      {/* Itinerary feed */}
      <main className="flex-1 bg-gray-50 pb-4">
        <div className="max-w-lg mx-auto">
          {/* Pull to refresh indicator */}
          {isRefreshing && (
            <div className="flex justify-center py-4">
              <svg className="animate-spin h-6 w-6 text-primary" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
                <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
                <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
              </svg>
            </div>
          )}

          {/* Itineraries */}
          {isLoadingItineraries ? (
            Array(3).fill(0).map((_, i) => (
              <div key={i} className="bg-white border border-gray-200 rounded-lg overflow-hidden mb-4">
                <div className="flex items-center p-4">
                  <Skeleton className="h-10 w-10 rounded-full" />
                  <div className="ml-3">
                    <Skeleton className="h-4 w-24" />
                    <Skeleton className="h-3 w-16 mt-1" />
                  </div>
                </div>
                <Skeleton className="h-5 w-3/4 mx-4" />
                <Skeleton className="h-96 w-full" />
                <div className="p-4">
                  <Skeleton className="h-4 w-20 mb-2" />
                  <Skeleton className="h-4 w-full mb-2" />
                  <Skeleton className="h-4 w-2/3" />
                </div>
              </div>
            ))
          ) : (
            // Use sample itineraries for now
            sampleItineraries.map(itinerary => (
              <ItineraryPost
                key={itinerary.id}
                id={itinerary.id}
                user={itinerary.user}
                title={itinerary.title}
                destination={itinerary.destination}
                duration={itinerary.duration}
                images={itinerary.images}
                description={itinerary.description}
                likesCount={itinerary.likesCount}
                commentsCount={itinerary.commentsCount}
                createdAt={itinerary.createdAt}
                tags={itinerary.tags}
                difficulty={itinerary.difficulty as "Easy" | "Moderate" | "Challenging"}
                budget={itinerary.budget}
                tripType={itinerary.tripType}
              />
            ))
          )}
        </div>
      </main>
    </div>
  );
}
