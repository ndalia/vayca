import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "wouter";
import { Navbar } from "@/components/layout/navbar";
import { Footer } from "@/components/layout/footer";
import { ItineraryCard } from "@/components/itinerary-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { 
  Select, 
  SelectContent, 
  SelectItem, 
  SelectTrigger, 
  SelectValue 
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { sampleItineraries } from "@/lib/map-utils";
import { Search, Filter, Plus } from "lucide-react";

export default function Itineraries() {
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  
  // Mock user for development
  const user = {
    id: 1,
    name: "Sarah Thompson",
    email: "sarah@example.com",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  };

  const { data: itineraries, isLoading } = useQuery({
    queryKey: ['/api/itineraries'],
    enabled: false, // Disable real API call for now
  });

  // Filter the itineraries based on search and category filter
  const filteredItineraries = sampleItineraries.filter(itinerary => {
    const matchesSearch = search === "" || 
      itinerary.title.toLowerCase().includes(search.toLowerCase()) ||
      itinerary.destination.toLowerCase().includes(search.toLowerCase()) ||
      itinerary.description.toLowerCase().includes(search.toLowerCase());
    
    const matchesFilter = filter === "all" || 
      (filter === "mountain" && itinerary.category === "Mountain Getaway") ||
      (filter === "beach" && itinerary.category === "Beach Escape") ||
      (filter === "urban" && itinerary.category === "Urban Exploration");
    
    return matchesSearch && matchesFilter;
  });

  return (
    <div className="min-h-screen flex flex-col">
      <Navbar user={user} />
      
      <main className="flex-grow">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-12">
          <div className="flex flex-col md:flex-row md:items-center md:justify-between mb-8">
            <div>
              <h1 className="text-3xl font-bold font-serif text-gray-900">Travel Itineraries</h1>
              <p className="mt-2 text-gray-600">Discover detailed travel plans from our global community</p>
            </div>
            <div className="mt-4 md:mt-0">
              <Link href="/create-itinerary">
                <Button className="gap-2">
                  <Plus className="h-4 w-4" />
                  Create Itinerary
                </Button>
              </Link>
            </div>
          </div>

          <div className="bg-white shadow rounded-lg mb-8">
            <div className="p-4 flex flex-col sm:flex-row gap-4">
              <div className="relative flex-grow">
                <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                  <Search className="h-5 w-5 text-gray-400" />
                </div>
                <Input
                  className="pl-10"
                  placeholder="Search itineraries..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>
              <div className="w-full sm:w-auto flex gap-2">
                <Select value={filter} onValueChange={setFilter}>
                  <SelectTrigger className="w-full sm:w-[180px]">
                    <SelectValue placeholder="All Categories" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All Categories</SelectItem>
                    <SelectItem value="mountain">Mountain Getaway</SelectItem>
                    <SelectItem value="beach">Beach Escape</SelectItem>
                    <SelectItem value="urban">Urban Exploration</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          </div>

          <Tabs defaultValue="all" className="mb-8">
            <TabsList className="grid w-full max-w-md grid-cols-3">
              <TabsTrigger value="all">All Itineraries</TabsTrigger>
              <TabsTrigger value="trending">Trending</TabsTrigger>
              <TabsTrigger value="favorite">My Favorites</TabsTrigger>
            </TabsList>
            
            <TabsContent value="all" className="mt-6">
              {isLoading ? (
                <div className="grid gap-8 md:grid-cols-2 lg:grid-cols-3">
                  {Array(6).fill(0).map((_, i) => (
                    <div key={i} className="flex flex-col rounded-lg shadow-lg overflow-hidden">
                      <Skeleton className="h-48 w-full" />
                      <div className="flex-1 bg-white p-6 flex flex-col justify-between">
                        <div className="flex-1">
                          <Skeleton className="h-4 w-20 mb-2" />
                          <Skeleton className="h-6 w-3/4 mb-3" />
                          <Skeleton className="h-4 w-full mb-2" />
                          <Skeleton className="h-4 w-full mb-2" />
                          <Skeleton className="h-4 w-2/3" />
                        </div>
                        <div className="mt-6 flex items-center">
                          <Skeleton className="h-10 w-10 rounded-full" />
                          <div className="ml-3 flex-1">
                            <Skeleton className="h-4 w-24 mb-1" />
                            <Skeleton className="h-3 w-32" />
                          </div>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              ) : filteredItineraries.length > 0 ? (
                <div className="grid gap-8 md:grid-cols-2 lg:grid-cols-3">
                  {filteredItineraries.map(itinerary => (
                    <ItineraryCard
                      key={itinerary.id}
                      id={itinerary.id}
                      title={itinerary.title}
                      destination={itinerary.destination}
                      description={itinerary.description}
                      coverImage={itinerary.coverImage}
                      user={itinerary.user}
                      rating={itinerary.rating}
                      category={itinerary.category}
                      categoryColor={itinerary.categoryColor as any}
                      createdAt={itinerary.createdAt}
                      viewCount={itinerary.viewCount}
                    />
                  ))}
                </div>
              ) : (
                <div className="text-center py-12">
                  <h3 className="text-lg font-medium text-gray-900 mb-2">No itineraries found</h3>
                  <p className="text-gray-500">Try adjusting your search or filter criteria</p>
                </div>
              )}
            </TabsContent>

            <TabsContent value="trending" className="mt-6">
              <div className="grid gap-8 md:grid-cols-2 lg:grid-cols-3">
                {sampleItineraries
                  .sort((a, b) => b.viewCount - a.viewCount)
                  .map(itinerary => (
                    <ItineraryCard
                      key={itinerary.id}
                      id={itinerary.id}
                      title={itinerary.title}
                      destination={itinerary.destination}
                      description={itinerary.description}
                      coverImage={itinerary.coverImage}
                      user={itinerary.user}
                      rating={itinerary.rating}
                      category={itinerary.category}
                      categoryColor={itinerary.categoryColor as any}
                      createdAt={itinerary.createdAt}
                      viewCount={itinerary.viewCount}
                    />
                  ))}
              </div>
            </TabsContent>

            <TabsContent value="favorite" className="mt-6">
              <div className="text-center py-12">
                <h3 className="text-lg font-medium text-gray-900 mb-2">Your favorites will appear here</h3>
                <p className="text-gray-500 mb-6">
                  Bookmark itineraries you love to save them to your favorites
                </p>
                <Link href="/itineraries">
                  <Button variant="outline">Browse Itineraries</Button>
                </Link>
              </div>
            </TabsContent>
          </Tabs>

          <div className="flex justify-center mt-8">
            <Button variant="outline">Load More</Button>
          </div>
        </div>
      </main>
      
      <Footer />
    </div>
  );
}
