import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navbar } from "@/components/layout/navbar";
import { Footer } from "@/components/layout/footer";
import { MapView } from "@/components/map/map-view";
import { DestinationCard } from "@/components/destination-card";
import { PreferenceCard } from "@/components/preference-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { popularDestinations, travelCategories } from "@/lib/map-utils";
import { Search, MapPin } from "lucide-react";

export default function Explore() {
  const [searchTerm, setSearchTerm] = useState("");
  const [selectedCategories, setSelectedCategories] = useState<string[]>([]);

  // Mock user for development
  const user = {
    id: 1,
    name: "Sarah Thompson",
    email: "sarah@example.com",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  };

  const { data: destinations, isLoading } = useQuery({
    queryKey: ['/api/destinations'],
    enabled: false, // Disable real API call for now
  });

  // Filter destinations based on search term
  const filteredDestinations = popularDestinations.filter(destination => {
    if (searchTerm === "") return true;
    
    return (
      destination.name.toLowerCase().includes(searchTerm.toLowerCase()) ||
      destination.country.toLowerCase().includes(searchTerm.toLowerCase())
    );
  });

  const toggleCategory = (id: string, selected: boolean) => {
    if (selected) {
      setSelectedCategories([...selectedCategories, id]);
    } else {
      setSelectedCategories(selectedCategories.filter(categoryId => categoryId !== id));
    }
  };

  return (
    <div className="min-h-screen flex flex-col bg-gray-50">
      <Navbar user={user} />
      
      <main className="flex-grow">
        {/* Hero Section */}
        <section className="relative bg-gray-900 text-white">
          <div className="absolute inset-0 overflow-hidden">
            <img 
              src="https://images.unsplash.com/photo-1488646953014-85cb44e25828?ixlib=rb-1.2.1&auto=format&fit=crop&w=1350&q=80" 
              alt="World map with travel pins" 
              className="w-full h-full object-cover opacity-60" 
            />
          </div>
          <div className="relative max-w-7xl mx-auto py-16 px-4 sm:py-24 sm:px-6 lg:px-8">
            <h1 className="text-4xl font-extrabold tracking-tight font-serif sm:text-5xl lg:text-6xl">
              Explore the World
            </h1>
            <p className="mt-6 text-xl max-w-3xl">
              Discover amazing destinations, popular landmarks, and hidden gems around the globe
            </p>
            <div className="mt-10 max-w-xl">
              <div className="bg-white rounded-lg shadow-xl overflow-hidden">
                <div className="p-4">
                  <div className="relative">
                    <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                      <Search className="h-5 w-5 text-gray-400" />
                    </div>
                    <Input 
                      className="pl-10" 
                      placeholder="Search destinations..." 
                      value={searchTerm}
                      onChange={(e) => setSearchTerm(e.target.value)}
                    />
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>
        
        {/* Map View Section */}
        <section className="py-12 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div className="mb-8">
            <h2 className="text-3xl font-serif font-bold text-gray-900">Interactive Map</h2>
            <p className="mt-2 text-gray-600">Discover destinations and find your next adventure</p>
          </div>
          
          <MapView />
        </section>
        
        {/* Popular Destinations Grid */}
        <section className="py-12 bg-white">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
            <div className="mb-8">
              <h2 className="text-3xl font-serif font-bold text-gray-900">Popular Destinations</h2>
              <p className="mt-2 text-gray-600">Explore the most visited places by travelers</p>
            </div>
            
            <Tabs defaultValue="all" className="mb-8">
              <TabsList className="w-full max-w-md grid grid-cols-4">
                <TabsTrigger value="all">All</TabsTrigger>
                <TabsTrigger value="europe">Europe</TabsTrigger>
                <TabsTrigger value="asia">Asia</TabsTrigger>
                <TabsTrigger value="americas">Americas</TabsTrigger>
              </TabsList>
              
              <TabsContent value="all" className="mt-6">
                <div className="grid gap-6 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4">
                  {isLoading ? (
                    Array(8).fill(0).map((_, i) => (
                      <Card key={i} className="overflow-hidden">
                        <Skeleton className="h-32 w-full" />
                        <CardContent className="p-4">
                          <Skeleton className="h-5 w-2/3 mb-2" />
                          <Skeleton className="h-4 w-1/3 mb-3" />
                          <Skeleton className="h-9 w-full" />
                        </CardContent>
                      </Card>
                    ))
                  ) : filteredDestinations.length > 0 ? (
                    filteredDestinations.map(destination => (
                      <DestinationCard
                        key={destination.id}
                        id={destination.id}
                        name={destination.name}
                        country={destination.country}
                        imageUrl={`https://images.unsplash.com/photo-1502602898657-3e91760cbb34?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80`}
                        itineraryCount={Math.floor(Math.random() * 500) + 100}
                      />
                    ))
                  ) : (
                    <div className="col-span-full text-center py-12">
                      <MapPin className="h-12 w-12 text-gray-400 mx-auto mb-4" />
                      <h3 className="text-lg font-medium text-gray-900 mb-2">No destinations found</h3>
                      <p className="text-gray-500">Try adjusting your search criteria</p>
                    </div>
                  )}
                </div>
              </TabsContent>
              
              <TabsContent value="europe" className="mt-6">
                <div className="grid gap-6 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4">
                  {filteredDestinations
                    .filter(d => ["France", "Italy", "Greece", "Spain"].includes(d.country))
                    .map(destination => (
                      <DestinationCard
                        key={destination.id}
                        id={destination.id}
                        name={destination.name}
                        country={destination.country}
                        imageUrl={`https://images.unsplash.com/photo-1467269204594-9661b134dd2b?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80`}
                        itineraryCount={Math.floor(Math.random() * 500) + 100}
                      />
                    ))}
                </div>
              </TabsContent>
              
              <TabsContent value="asia" className="mt-6">
                <div className="grid gap-6 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4">
                  {filteredDestinations
                    .filter(d => ["Japan", "Thailand"].includes(d.country))
                    .map(destination => (
                      <DestinationCard
                        key={destination.id}
                        id={destination.id}
                        name={destination.name}
                        country={destination.country}
                        imageUrl={`https://images.unsplash.com/photo-1503301360699-4e60be128e05?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80`}
                        itineraryCount={Math.floor(Math.random() * 500) + 100}
                      />
                    ))}
                </div>
              </TabsContent>
              
              <TabsContent value="americas" className="mt-6">
                <div className="grid gap-6 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4">
                  {filteredDestinations
                    .filter(d => ["USA", "Canada"].includes(d.country))
                    .map(destination => (
                      <DestinationCard
                        key={destination.id}
                        id={destination.id}
                        name={destination.name}
                        country={destination.country}
                        imageUrl={`https://images.unsplash.com/photo-1549944850-84e00be4203b?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80`}
                        itineraryCount={Math.floor(Math.random() * 500) + 100}
                      />
                    ))}
                </div>
              </TabsContent>
            </Tabs>
          </div>
        </section>
        
        {/* Travel Preferences Section */}
        <section className="py-12 bg-gray-50">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
            <div className="text-center mb-10">
              <h2 className="text-3xl font-serif font-bold text-gray-900">Travel Interests</h2>
              <p className="mt-2 text-gray-600">Select your preferences to get personalized recommendations</p>
            </div>
            
            <div className="grid gap-6 grid-cols-2 sm:grid-cols-3 lg:grid-cols-6">
              {travelCategories.map(category => (
                <PreferenceCard
                  key={category.id}
                  id={category.id}
                  name={category.name}
                  imageUrl={category.imageUrl}
                  selected={selectedCategories.includes(category.id)}
                  onToggle={toggleCategory}
                />
              ))}
            </div>
            
            <div className="mt-10 text-center">
              <Button>Update Preferences</Button>
            </div>
          </div>
        </section>
      </main>
      
      <Footer />
    </div>
  );
}
