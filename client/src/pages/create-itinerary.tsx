import { Navbar } from "@/components/layout/navbar";
import { Footer } from "@/components/layout/footer";
import { ItineraryForm } from "@/components/itinerary/itinerary-form";
import { useToast } from "@/hooks/use-toast";
import { useLocation } from "wouter";

export default function CreateItinerary() {
  const { toast } = useToast();
  const [_, setLocation] = useLocation();
  
  // Mock user for development
  const user = {
    id: 1,
    name: "Sarah Thompson",
    email: "sarah@example.com",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  };

  const handleSuccess = () => {
    toast({
      title: "Success!",
      description: "Your itinerary has been created.",
    });
    setLocation("/itineraries");
  };

  return (
    <div className="min-h-screen flex flex-col">
      <Navbar user={user} />
      
      <main className="flex-grow">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-12">
          <h1 className="text-3xl font-bold font-serif text-gray-900 mb-8">Create New Itinerary</h1>
          
          <ItineraryForm userId={user.id} onSuccess={handleSuccess} />
        </div>
      </main>
      
      <Footer />
    </div>
  );
}
